# CHS (Simplified Chinese) backfill failsafe — design

**Date:** 2026-09-19
**Status:** Approved (design); pending implementation plan
**Branch context:** local `deploy/public-binders` (internal doc — must NOT ride into any
upstream PR, per CLAUDE.md; the source dataset's license is non-commercial/research-only
with no redistribution, which is the deploy-only decision's actual reason, not just
precedent-following)

## Problem

TCGdex is the app's only card catalogue source. For the Simplified Chinese (`zh-cn`)
"C"-scheme sets (China's own numbering, distinct from the international `sv*` scheme —
`CSV1C`…`CSV9C`, `CSV9.5C`, all `CBB*C`, `CS*C`, `CSM*C`) it has **set metadata but zero
card-level data**. Confirmed directly against TCGdex's own API, not just our mirror:
`GET https://api.tcgdex.net/v2/zh-cn/sets/CSV9.5C` returns `"cards": []` alongside a
correct `cardCount.official: 208`. As of 2026-09-19 this affects 48 zh-cn sets (0 synced
cards each), confirmed unaffected by a full sync since `zh-cn` is already enabled in
`tcgdex_sync_languages` — there is nothing there for a sync to pull.

The only alternative source found that actually carries this data is
**`duanxr/PTCG-CHS-Datasets`** on GitHub, a single JSON file mirroring what its own README
describes as the official Simplified Chinese card database (rich fields: attacks, HP,
weakness/resistance, illustrator, images), pushed same-day as this design (actively
maintained, 83 stars). Confirmed it has `CSV9.5C` specifically: 601 card rows across 259
unique card numbers. Other candidates were ruled out: **TCGCSV** (the existing Japan
failsafe's source) has no Chinese category at all — only `Pokemon` (3) and
`Pokemon Japan` (85); **PikaQian API** and **pokemontcgapi.com** both require an API key
and are metered/paid beyond a small trial, with the latter's own docs admitting
"Simplified Chinese cards have no price rows yet"; **SimplifiedTCG.com** returned HTTP 403
on fetch, so its terms and coverage couldn't be verified.

## Goal (scope)

An **admin-triggered, standalone** job, structurally identical to the existing
`tcgcsv_backfill` (Japan) failsafe, that **inserts cards into zh-cn "C"-scheme sets
already present in the DB with zero native cards**, sourced from PTCG-CHS-Datasets, as
**borrowed rows** that a later native TCGdex sync would overwrite in place (should TCGdex
ever add native support for this numbering scheme — not expected, but the mechanism is
free to inherit).

**Minimal field scope, by explicit choice** (this source has far richer data than TCGCSV —
HP, attacks, weakness/resistance, retreat, illustrator, a Pokédex number — but populating
those requires building and validating a numeric-code → type-name mapping table for the
source's `attribute`/`weaknessType`/`resistanceType`/ability-cost codes, which is real,
unvalidated risk across an entire set in one shot). This job populates only what the
existing TCGCSV failsafe populates: name, number, rarity, image, variant flags. No prices
either — unlike TCGCSV/TCGplayer, this source has no pricing data at all, so price fields
stay null (the app already handles cards with no price data).

Out of scope (deliberately):
- HP/attacks/weakness/resistance/retreat/illustrator/dex_ids — explicitly deferred, not
  because they're unwanted, but because the type-code mapping needed for them is
  unvalidated. A clean follow-up once the minimal version is proven against real
  production data.
- No changes to existing native rows or set metadata.
- No creation of sets TCGdex lacks entirely (same rule as TCGCSV).
- No hook into the recurring `full_sync`.
- **Bulk "all empty CHS sets" application is built but not run in the same pass as this
  design.** Scale check: ~54 sets, ~12,200 unique card numbers, ~19,100 source rows total
  — an order of magnitude bigger than TCGCSV's Japan gap-filling (40 cards). First real
  run targets `CSV9.5C` only (`--set`); `--all-empty-chs` stays available for a deliberate
  follow-up once the single-set run is verified live.

## Key facts established during design

- **ID format matches exactly.** Native zh-cn cards already use
  `{tcg_set_id}-{number3}_zh-cn` (confirmed e.g. `SV10-092_zh-cn`, `tcg_card_id=SV10-092`,
  `number=092`). The source's `details.collectionNumber` (`"001/208"`) needs only the same
  3-digit zero-pad the existing `tcgcsv_backfill.normalize_number()` already does — reused
  as-is, not reimplemented.
- **`card_upsert.upsert_card` already resets `data_source_provider` to `None` on any
  upsert that doesn't explicitly set it** (see `backend/services/card_upsert.py:30-31`).
  Using the identical id scheme means a hypothetical future native TCGdex sync for this
  scheme reconciles for free — no new reconciliation code needed.
- **Multiple source rows per physical card number.** `CSV9.5C` has 601 card rows across
  259 unique `collectionNumber`s — one row per rarity tier (`C`/`C★`/`C★★`/`U`/`RR`/…), the
  same "several source rows fold into one Card row with variant flags" shape TCGCSV's
  `build_borrowed_card()` already handles for TCGplayer's per-variant products.
- **Native zh-cn `rarity` vocabulary is coarse**: only 5 distinct values exist across all
  currently-synced zh-cn cards — `Common`, `Uncommon`, `Rare`, `Double rare`, `None`. Full
  mapping table: `C`/`C★`/`C★★` → `Common`; `U`/`U★`/`U★★` → `Uncommon`; `R`/`R★`/`R★★`/`RR`
  → `Rare`/`Double rare` respectively (`RR` is the distinct double-rare tier, the plain `R`
  family maps to `Rare`); `SR`/`SAR`/`UR`/`ACE` have no clean equivalent and map to `Rare`
  (closest existing bucket) rather than inventing a new rarity string the rest of the app
  doesn't expect. Any `rarityText` not in this table falls back to `None`, matching
  TCGdex's own catch-all usage of that value rather than silently guessing.
- **Images hotlink directly, no proxy** — same pattern as TCGCSV hotlinking TCGPlayer's
  CDN. `raw.githubusercontent.com` is already in `frontend/nginx.conf`'s CSP `img-src`
  allowlist (used for something else already), so no config change needed. The backend's
  `image_url_security.py` SSRF guard only applies to *user-submitted* custom image URLs,
  not to sync-populated `images_small`/`images_large` — confirmed by grep, same as TCGCSV's
  images bypass it today.
- **No per-set API** — unlike TCGCSV (small per-group HTTP calls), this source is one
  ~27MB JSON file covering every set. Fetching it fresh per targeted set would be wasteful
  across a multi-set run; the client fetches and parses it once per `run()` invocation and
  holds the parsed dict in memory for that run's duration. No on-disk caching — a run is an
  infrequent admin action, and a fresh ~27MB download per invocation is cheap enough
  against a background job.
- **License is real, not just precedent.** The dataset's README: "non-commercial, academic,
  or research purposes... no redistribution... contact Pokémon Shanghai" for commercial
  use. This is the actual reason this stays local-only, not merely "match how TCGCSV was
  done."

## Architecture

```
backend/services/chs_client.py         fetches + parses the PTCG-CHS-Datasets JSON (no auth)
    get_collection(commodity_code) -> dict | None
        - fetches https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/ptcg_chs_infos.json
          once per client instance, caches the parsed `collections` list in memory
        - looks up by `commodityCode` (== TCGdex `tcg_set_id`, e.g. "CSV9.5C")
    - single _get_json-equivalent seam so tests can stub it, mirrors tcgcsv_client.py

backend/services/chs_backfill.py       orchestration (unit-testable, minimal DB coupling)
    normalize_number(value)            reused from tcgcsv_backfill (same "001/208" -> (1,"001") shape)
    map_rarity(rarity_text) -> str     CHS rarity tier -> existing 5-value zh-cn vocabulary
    group_cards_by_number(cards) -> dict[number3, list[dict]]
    build_borrowed_card(set_row, number3, variant_rows) -> dict (upsert shape)
    plan_backfill(db, set_row, *, client=chs_client) -> BackfillPlan
        - missing = source numbers - existing native numbers for (tcg_set_id, 'zh-cn')
        - (for these sets "missing" == "all of them", but the diff logic is identical to
          TCGCSV's and stays correct if TCGdex ever adds a partial native set)
    apply_backfill(db, set_row, *, dry_run, per_set_cap, total_cap, inserted_so_far, client)
        - for each planned card: card_upsert.upsert_card(...) only if id not already present
        - respects caps; never updates native rows

backend/scripts/backfill_chs.py        CLI runner, mirrors backfill_tcgcsv.py
    --set CSV9.5C_zh-cn | --all-empty-chs
    --dry-run (default) | --apply
    --yes                              required alongside --apply

backend/api/sync.py                    POST /sync/backfill-chinese (admin-only)
    payload: { set_id: str | None, all_empty_chs: bool, apply: bool }
    mirrors POST /sync/backfill-japanese exactly
```

### Data flow

Admin triggers (CLI or endpoint) → for the targeted zh-cn set(s) already in the DB →
`chs_client` fetches+parses the dataset once → look up the set's collection by
`commodityCode` → group cards by number → diff against existing native numbers → insert
missing numbers as borrowed rows tagged `ptcg-chs` → (if TCGdex ever adds native data for
this scheme) a later native sync upserts the same ids and clears the tag.

## Field mapping (PTCG-CHS-Datasets -> Card)

One card row per `collectionNumber`, folding that number's rarity-tier rows together:

| Card field | Source | Example (CSV9.5C card 001) |
|---|---|---|
| `id` | `{tcg_set_id}-{num3}_zh-cn` | `CSV9.5C-001_zh-cn` |
| `tcg_card_id` | `{tcg_set_id}-{num3}` | `CSV9.5C-001` |
| `set_id`, `lang` | set id, `zh-cn` | `CSV9.5C`, `zh-cn` |
| `number` | `"001/208"` -> zero-pad 3 | `001` |
| `name` | `details.cardName` (base row) | `蛋蛋` |
| `rarity` | `details.rarityText` -> mapped | `C` -> `Common` |
| `images_small` / `images_large` | `raw.githubusercontent.com/.../{image}` | `.../img/482/0.png` |
| `variants_normal` / `variants_reverse` / `variants_holo` | from the number's rarity-tier rows | see below |
| `data_source_provider` | constant | `ptcg-chs` |
| `is_custom` | `False` | — |
| `is_digital` | inherited from the set flag | — |

Variant mapping: base rarity tier (`C`/`U`/`R`/`RR`/etc., no suffix) → `variants_normal`;
`★` suffix → `variants_reverse`; `★★` suffix → `variants_holo`. This is an approximation
(the source doesn't label variants the way TCGdex does) but keeps borrowed rows usable
with the existing `CardStateIndicators` UI without new frontend variant logic.

Known limitation (accepted, same shape as TCGCSV's): borrowed rows carry no attack/HP/text
data and no price — visibly sparser than a native row. That's why they're tagged.
`providerLabel.js` gets a new `"ptcg-chs"` entry so `FallbackBadges.jsx` renders it without
further changes (the component already reads `card.data_source_provider` generically).

## Safety (live production DB)

- **Dry-run by default.** Same as TCGCSV: nothing writes without `--apply`.
- **Backup first.** `--apply` without `--yes` prints the same `pg_dump` warning from
  CLAUDE.md and refuses to run.
- **Idempotent.** Inserts only ids not already present; never touches a native row
  (`data_source_provider IS NULL`) or set metadata.
- **Sets already in the DB only** — never creates sets.
- **Sanity caps.** Per-set default 400 (safely above the largest known set's 259 unique
  numbers); total default kept at TCGCSV's existing 5000 for now since the single-set
  rollout (`CSV9.5C`, 259 cards) doesn't need a higher ceiling yet — raising it is a
  one-line change whenever `--all-empty-chs` actually gets run.
- **No set-id alignment guard equivalent needed.** TCGCSV's guard exists because TCGplayer
  group abbreviations can drift from TCGdex's `tcg_set_id` naming (the `SV4a` mislabel).
  Here `commodityCode` is looked up by exact string match against `tcg_set_id`; a
  non-matching/missing collection simply yields nothing to plan (same practical effect,
  simpler because there's no separate "abbreviation" concept to drift).

## Trigger surface

- Primary: `scripts/backfill_chs.py` in the backend container (`--set CSV9.5C_zh-cn`,
  `--dry-run`/`--apply --yes`).
- Admin endpoint: `POST /sync/backfill-chinese`, same shape as the existing
  `/sync/backfill-japanese`.
- Provenance UI: `FallbackBadges.jsx`'s existing generic `data_source_provider` badge
  picks this up automatically once `providerLabel.js` has a `"ptcg-chs"` entry.

## Testing (backend `unittest`, in-container, no live network — per CLAUDE.md)

- `chs_client`: parsing against a small saved fixture JSON (not the live 27MB file);
  lookup-by-`commodityCode`, missing-set returns `None`.
- `chs_backfill`: number zero-padding (reused), rarity mapping table (all known tiers +
  unknown-tier fallback), rarity-tier -> variant-flag grouping, `build_borrowed_card` id/tag
  mapping, `plan_backfill` diff logic.
- Idempotency (re-run inserts 0) and native-overwrite-clears-tag (reuses the same
  `card_upsert` behavior TCGCSV's tests already cover, but worth one direct test here too).
- CLI script: mirrors `test_tcgcsv_script.py` — apply-without-yes refusal, dry-run vs apply,
  single-set targeting.
- No frontend test needed — `FallbackBadges.jsx`'s badge rendering is already covered
  generically by `CardStateIndicators.test.js`; only `providerLabel.js`'s existing
  deploy-only test file gets one more case for `"ptcg-chs"`.

Run via the containerized command in CLAUDE.md:
`docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`

## Open follow-ups (not in this scope)

- Rich field backfill (HP/attacks/weakness/resistance/retreat/illustrator/dex_ids) once the
  type-code mapping table is built and validated — explicitly deferred, see Goal.
- Running `--all-empty-chs` across all ~54 sets, once the single-set (`CSV9.5C`) rollout is
  verified live and the total cap is deliberately raised.
- If commercial/redistribution terms are ever secured from the dataset's owner, revisit
  whether this becomes upstream-PR material (unlikely to be worth pursuing either way,
  since TCGdex — not this app — would be the natural place for a licensed integration).
