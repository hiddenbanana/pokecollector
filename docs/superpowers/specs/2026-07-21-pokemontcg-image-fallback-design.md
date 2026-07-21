# pokemontcg.io live image fallback — design

**Date:** 2026-07-21
**Status:** Approved (design); pending implementation plan
**Branch context:** local `deploy/public-binders` (internal doc — must NOT ride into any upstream PR, per CLAUDE.md)

## Problem

Cards with no image go through a fallback chain today: native TCGdex `images_small`/
`images_large` → the other size → `custom_image_url` (manual per-card override) → the
frontend's `/cardback.jpg` placeholder (`backend/api/images.py:_card_back_response`, see
`GET /api/images/card/{card_id}/{size}`). The `tcgcsv_backfill.py` job also proactively
fills images for backfilled Japanese cards from TCGplayer product data. But cards that fall
through all of these still just show a placeholder, even when a real image exists elsewhere.

`pokemontcg.io` is a well-established free card API not currently used anywhere in this
codebase (confirmed via grep) that can fill some of this gap — but only for English cards;
the prior TCGCSV backfill design doc already established `pokemontcg.io` has no Japanese set
numbering, which is why it wasn't usable there.

## Goal (scope)

A **live, per-request fallback**: when `get_card_image()` finds no image for an
**English-language** card, it queries `pokemontcg.io` (no API key), and on a confident match
persists the result into `custom_image_url` so it's never queried again for that card.
Misses are also remembered so they're never retried. This is a request-time fallback, not a
batch job — it only ever runs for the (presumably small) set of cards actually being viewed
that have no image.

Out of scope (deliberately):
- Non-English cards (pokemontcg.io has effectively no coverage; not attempted at all).
- An admin-configurable API key / Settings UI entry (unauthenticated calls only, per
  decision below — simplest option, revisit only if the unauthenticated rate limit becomes a
  real bottleneck).
- A batch/backfill version of this (the existing `tcgcsv_backfill.py` pattern is unrelated —
  this only fires reactively on view).
- Any change to `_card_back_response()`'s placeholder asset or to non-card (set logo/symbol)
  fallback logic.
- Automatically re-checking cards after a confirmed miss (no TTL/expiry on the negative
  cache — a confirmed miss is permanent unless someone manually clears
  `pokemontcg_checked_at`).

## Key decisions established during design

- **Integration point:** live per-request fallback inside `get_card_image()`, not the batch
  backfill path — chosen over batch-only or both, to keep this decoupled from the TCGCSV
  backfill's cadence and scope.
- **Matching:** English-only (`card.lang == "en"`), matched by set name + card number (via
  the card's `Set` row), with the returned card's name checked before accepting a match —
  chosen over building a hand-maintained TCGdex↔pokemontcg.io set-ID mapping table (more
  upkeep) or attempting all languages (low payoff, higher mismatch risk).
- **Persistence:** a confirmed hit is written into `custom_image_url` (reusing the existing
  column, the existing `_get_or_fetch_custom_image()` safety/size-cap/caching path, and the
  existing "🖼 Custom image" provenance badge in `FallbackBadges.jsx` — no new frontend code)
  — chosen over an ephemeral-only redirect or an in-memory TTL cache, because it survives
  restarts and costs nothing extra to serve on repeat views.
- **API key:** unauthenticated calls only — chosen over the `GEMINI_API_KEY`-style
  admin-configurable-Setting pattern, since this fallback should only ever fire for a small,
  slowly-shrinking set of genuinely-imageless cards.
- **Negative caching:** confirmed misses (200 OK, empty result set) are remembered via a new
  `Card.pokemontcg_checked_at` column so they're never retried — chosen over always-retry, to
  protect the shared unauthenticated rate limit from cards that will never resolve.
  Transient failures (timeout, 5xx, 429, network error) do **not** set this marker, so they
  retry on a future view instead of being permanently blacklisted.

## Architecture

```
backend/services/pokemontcg_fallback.py   (new)
    try_pokemontcg_fallback(db, card) -> str | None

backend/api/images.py   get_card_image()   (modified)
    ...existing resolution: requested_url -> alternate_api_url -> custom_image_url...
    if not url and card.lang == "en" and card.pokemontcg_checked_at is None:
        found = try_pokemontcg_fallback(db, card)
        if found:
            url = found   # now flows through the existing custom-image path below
    if not url:
        return _card_back_response()
    ...existing custom_image_url == url branch handles fetch + ImageCache...
```

`try_pokemontcg_fallback` is the only new component. It owns all network I/O, all error
handling, and all writes to `Card.custom_image_url` / `Card.pokemontcg_checked_at`. The
endpoint itself only decides *when* to call it and treats its return value the same way it
already treats a pre-existing `custom_image_url`.

## Data flow

1. Card viewed, no `images_small`/`images_large`/`custom_image_url`, `card.lang == "en"`,
   `card.pokemontcg_checked_at is None`.
2. `try_pokemontcg_fallback` looks up the card's `Set` row for its name, queries
   `https://api.pokemontcg.io/v2/cards` filtered by set name + card number.
3. **Confirmed match** (name on the returned card matches ours): pokemontcg.io's response
   carries its own `images.large`/`images.small` pair (same shape as our own fields); prefer
   `images.large`, fall back to `images.small` if large is absent. Write that URL to
   `custom_image_url` (a single field, same as today's existing manual-override behavior —
   it already serves both the `small` and `large` proxy endpoints from one URL), set
   `pokemontcg_checked_at = now()`, commit. Return the URL.
4. **Confirmed miss** (200 OK, no matching result): set `pokemontcg_checked_at = now()` only,
   commit. Return `None`.
5. **Transient failure** (timeout/5xx/429/network error): return `None`, write nothing.
6. Endpoint: hit → served via the existing custom-image fetch/cache path. Miss or failure →
   falls through to `_card_back_response()` exactly as today.
7. Any future view of the same card: step 1's guard (`pokemontcg_checked_at is None`, or a
   populated `custom_image_url`) skips the external call entirely — hit and confirmed-miss
   cards are both settled permanently; only transient-failure cards retry.

## Error handling

All exceptions from the HTTP call, JSON parsing, or matching logic are caught **inside**
`try_pokemontcg_fallback` and treated as the transient-failure case (return `None`, no
marker written) — they never bubble into `get_card_image()`. This mirrors the endpoint's
existing `except (HTTPException, ValueError): return _card_back_response()` behavior for the
rest of the resolution chain: a failure here degrades to the placeholder for that one
request, nothing more.

## Schema change

One new nullable column: `Card.pokemontcg_checked_at` (DateTime). Added via a `migrate_*`
function in `backend/database.py`, per this repo's no-Alembic convention (see CLAUDE.md).

## Testing

Backend unit tests (`unittest`, per repo convention) in `backend/tests/`, mocking the httpx
call inside `pokemontcg_fallback.py`:

- Confirmed match → `custom_image_url` and `pokemontcg_checked_at` both written; returned
  URL flows through to the response.
- Confirmed miss → `pokemontcg_checked_at` written, `custom_image_url` left `None`.
- Non-English card → external call never made.
- Already-checked card (`pokemontcg_checked_at` set) → external call never made.
- Card that already has `custom_image_url` set (independent of this feature) → external call
  never made (existing resolution order already short-circuits before reaching this step).
- Transient error (mocked timeout / 5xx / 429) → returns `None`, no marker written, no
  exception propagates.
- Endpoint-level: `get_card_image()` falls back to `_card_back_response()` on both a
  confirmed miss and a transient failure, and serves the fetched image on a confirmed match.
