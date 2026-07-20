# TCGCSV backfill failsafe — design

**Date:** 2026-07-20
**Status:** Approved (design); pending implementation plan
**Branch context:** local `deploy/public-binders` (internal doc — must NOT ride into any upstream PR, per CLAUDE.md)

## Problem

TCGdex is the app's only card catalogue source. Its data for some Japanese sets is
incomplete: `SV4a` (Shiny Treasure ex) has 320 of 360 numbered cards — it omits card
numbers **127–146** and **148–167** (40 cards). Confirmed the gap exists in TCGdex's own
API, not just our mirror: `GET https://api.tcgdex.net/v2/ja/sets/SV4a` returns the same 320,
and `GET .../cards/SV4a-162` is a 404. So a Japanese binder shows a visible jump (e.g.
147 → 168) and cannot represent, collect, or price those cards.

The only alternative source that actually carries Japanese cards is **TCGplayer**, mirrored
for free (no auth) by **TCGCSV** (`tcgcsv.com`) under a dedicated **"Pokemon Japan"**
category (id `85`). It lists all 360 SV4a numbers, including the 40 TCGdex is missing.
Other candidates were ruled out: `pokemontcg.io` is English/international-only (no JP set
numbering), `apitcg.com` returned no sets without a key, and `pokeapi.co` is a video-game
API with no TCG card data at all.

## Goal (scope)

An **admin-triggered, standalone** job that **inserts only the cards TCGdex is missing**
into Japanese sets already present in the DB, sourced from TCGCSV, as **fully-formed but
clearly-tagged "borrowed" rows** that a later native TCGdex sync overwrites in place.

Out of scope (deliberately):
- No changes to existing native rows or set metadata (the `SV4a` mislabel — see below — is
  left alone; noted for a separate upstream report).
- No creation of sets TCGdex lacks entirely.
- No hook into the recurring `full_sync`; this is a decoupled, auditable job.
- Not a general price-sync from TCGplayer.

## Key facts established during design

- **Set IDs align** between TCGdex and TCGplayer for JP sets (`SV3`, `SV3a`, `SV4a`, `SV4K`,
  `SV4M` all match as identifiers), so a `set_id + card_number` join is viable. The backfill
  still guards on this per-set (see Safety) rather than trusting it blindly.
- **TCGdex has `SV4a` misnamed** as レイジングサーフ (Raging Surf, a duplicate of `SV3a`); it
  should be シャイニートレジャーex / Shiny Treasure ex. This is a TCGdex data bug, out of
  scope for this job, worth reporting upstream.
- **JP card id format:** `SV4a-001_ja` (`id`), `SV4a-001` (`tcg_card_id`), `number=001`
  (zero-padded to 3). A synthesized missing card must match this exactly so upsert-by-id lets
  a future native sync overwrite it.
- **Card model already has TCGplayer-shaped USD price fields** (`price_tcg_normal_*`,
  `price_tcg_reverse_*`), so TCGCSV USD prices map in natively; display conversion is handled
  by the existing `exchange_rates` service.
- **`image_url_security.py` is an SSRF guard, not an allowlist** — it permits any publicly
  resolvable host, so `tcgplayer-cdn.tcgplayer.com` images are accepted without changes.
- **TCGCSV lists each variant as a separate product** (card 162 base = productId 567563;
  162 Mirror Holofoil = 577393), so the builder groups products by number into one card.

## Architecture

```
backend/services/tcgcsv_client.py      HTTP client for tcgcsv.com (no auth)
    list_japan_groups()   -> { set_id (abbrev, upper): groupId } for category 85
    get_group_products(groupId) -> product dicts (name, Number, subtype, imageUrl, productId)
    get_group_prices(groupId)   -> { productId: price row }
    - short-TTL cache; explicit timeouts; raises a typed error on failure (caller aborts set)

backend/services/tcgcsv_backfill.py    orchestration (unit-testable, minimal DB coupling)
    plan_backfill(db, set_row) -> BackfillPlan
        - alignment guard: TCGplayer group abbrev == set_row.tcg_set_id (case-insensitive)
        - group TCGCSV products by numeric card number
        - missing = TCGCSV numbers - existing native numbers for (tcg_set_id, 'ja')
        - returns list of planned borrowed cards + skipped/guard reasons
    build_borrowed_card(set_row, number, variant_products, prices) -> dict (upsert shape)
    apply_backfill(db, set_row, *, dry_run, caps) -> summary
        - for each planned card: card_upsert.upsert_card(...) ONLY if id not present
        - respects per-set / total caps; never updates native rows

backend/scripts/backfill_tcgcsv.py     runner (mirrors backfill_pokedex_metadata.py)
    --set SV4a_ja | --all-short-ja      target selection
    --dry-run (default) | --apply       write gate
    --yes                               required alongside --apply to confirm past the backup warning
    prints a plan table; --apply warns to pg_dump first

backend/api/<admin>                     thin admin-authed endpoint the settings button calls
    POST -> apply_backfill for a set or all short JP sets; returns inserted-count summary
```

### Data flow

Admin triggers → for each targeted JP set already in the DB → fetch TCGplayer group →
alignment guard → diff numbers → insert only missing numbers as borrowed rows tagged
`tcgplayer` → a later native TCGdex sync upserts the same ids and clears the tag.

## Data model change

One nullable column on `Card` (no Alembic in this repo — add a `migrate_add_data_source_provider`
function in `backend/database.py`, following the existing hand-written `migrate_*` pattern):

```python
Card.data_source_provider = Column(String, nullable=True)  # 'tcgplayer' on borrowed rows; NULL = native
```

Provider-level sibling of the existing `data_source_lang`. **`card_upsert.upsert_card` must set
`data_source_provider = None` when a native TCGdex row arrives** for the same id, so native
data overwrites borrowed data in place (same rule the existing `*_source_lang` tags follow).

## Field mapping (TCGCSV -> Card)

One card row per card *number*, folding that number's variant products together:

| Card field | Source | Example (card 162) |
|---|---|---|
| `id` | `{tcg_set_id}-{num3}_{lang}` | `SV4a-162_ja` |
| `tcg_card_id` | `{tcg_set_id}-{num3}` | `SV4a-162` |
| `set_id`, `lang` | set id, `ja` | `SV4a`, `ja` |
| `number` | `"162/190"` -> zero-pad 3 | `162` |
| `name` | base (non-suffixed) product name | `Letter of Encouragement` |
| `images_small` / `images_large` | TCGplayer CDN url | `.../567563_200w.jpg` |
| `variants_normal` / `variants_reverse` | from the number's subtypes | normal ✓, reverse ✓ |
| `price_tcg_normal_*` | USD price of the `Normal` product | market 0.05 |
| `price_tcg_reverse_*` | USD price of the holo/mirror product | market 0.63 |
| `price_market` / `price_low` | base variant USD | 0.05 / 0.01 |
| `data_source_provider` | constant | `tcgplayer` |
| `is_custom` | `False` (so native sync overwrites) | — |
| `is_digital` | inherited from the set flag | — |

Variant mapping: TCGCSV `subTypeName` values → variant booleans (`Normal` → `variants_normal`;
`Holofoil` / `Mirror Holofoil` / `Reverse Holofoil` → `variants_reverse`). Prices stay USD in
`price_tcg_*` (same as TCGdex's TCGplayer prices); no currency work here.

Known limitation (accepted): borrowed rows carry an **English name, English/TCGplayer art, and
no effect text** — visibly different from native JP neighbours. That's why they are tagged.

## Safety (live production DB)

- **Dry-run by default.** Script prints a plan; nothing is written without `--apply`.
- **Backup first.** `--apply` prints a clear pre-write warning naming the backend-container
  `pg_dump` command from CLAUDE.md and requires an explicit `--yes` confirmation flag to
  proceed. It does not run the backup itself (kept the operator's responsibility, decoupled
  from backup infra).
- **Idempotent.** Inserts only ids not already present; never updates a native row
  (`data_source_provider IS NULL`) or set metadata. Re-running is a no-op.
- **Set-id alignment guard.** Refuses a set unless the TCGplayer group abbreviation equals the
  TCGdex `tcg_set_id` (case-insensitive); mismatch skips with a warning. Defends against the
  set-naming drift observed with `SV4a`.
- **Sanity caps + graceful failure.** Per-set (default 400) and total (default 5000) insert
  caps so a malformed TCGCSV response cannot flood the DB; hitting a cap aborts with an error
  rather than a partial guess. A fetch failure aborts *that set* cleanly, leaving the DB
  consistent.
- **JP sets already in the DB only** — never creates sets.

## Trigger surface

- Primary: `scripts/backfill_tcgcsv.py` in the backend container
  (`--set SV4a_ja` | `--all-short-ja`, `--dry-run`/`--apply`).
- Admin button → thin admin-authed endpoint calling `apply_backfill`, returning an
  inserted-count summary.
- Provenance UI: extend the existing borrowed-source tag (today shows "via EN" for
  `data_source_lang`) to render **"via TCGplayer"** when `data_source_provider` is set;
  variant stack continues to use the existing `VariantPills` component.

## Testing (backend `unittest`, in-container, no live network — per CLAUDE.md)

- `tcgcsv_client` parsing against saved fixture JSON (groups / products / prices).
- `plan_backfill`: diff logic, alignment-guard skip, number zero-padding, variant grouping.
- `build_borrowed_card`: id / tag / price-field mapping.
- Idempotency (re-run inserts 0) and native-overwrite (upsert clears `data_source_provider`).
- Frontend: light — only if a testable util is added for the provenance tag; otherwise skip,
  matching the repo's existing frontend test surface.

Run via the containerized command in CLAUDE.md:
`docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`

## Open follow-ups (not in this scope)

- Report the `SV4a` mislabel (Raging Surf vs Shiny Treasure ex) upstream to TCGdex.
- Consider whether other JP sets are also short (the job's `--all-short-ja` mode surfaces this).
