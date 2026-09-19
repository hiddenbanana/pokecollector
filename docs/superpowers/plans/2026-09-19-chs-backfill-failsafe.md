# CHS Backfill Failsafe Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin-triggered job that inserts cards into Simplified Chinese ("C"-scheme,
e.g. `CSV9.5C`) sets TCGdex has zero card data for at all, sourced from the
`duanxr/PTCG-CHS-Datasets` GitHub JSON, as clearly-tagged "borrowed" rows a later native
sync would overwrite in place.

**Architecture:** A stdlib-simple HTTP client (`chs_client`) fetches and caches the single
~27MB dataset file and looks up a set's card list by `commodityCode`; a pure-ish
orchestration module (`chs_backfill`) diffs the source's card numbers against synced
native numbers per set, folds each number's rarity-tier rows into one borrowed `Card` row,
and inserts only the missing ones via the existing `card_upsert.upsert_card`. A CLI runner
and a thin admin endpoint trigger it, mirroring the existing `tcgcsv_client` /
`tcgcsv_backfill` / `backfill_tcgcsv.py` / `/sync/backfill-japanese` failsafe file-for-file.
Borrowed rows carry the existing `data_source_provider` tag (new value `"ptcg-chs"`) that
`upsert_card` already clears when native data arrives — no changes needed to that
mechanism.

**Tech Stack:** Python 3, SQLAlchemy, FastAPI, `httpx`; backend tests in `unittest` (run
in-container); React + Vitest frontend.

**Spec:** `docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md`

## Global Constraints

- Backend tests are **`unittest`, not pytest**. Run in-container:
  `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`
- Every backend test module guards imports with `@unittest.skipUnless(DEPS, ...)` and
  builds an in-memory DB via `create_engine("sqlite:///:memory:")` +
  `Base.metadata.create_all(engine)` + `sessionmaker(bind=engine, autoflush=False)`,
  matching every existing `test_tcgcsv_*.py` file.
- `Card.data_source_provider` **already exists** (added for the TCGCSV failsafe) — no
  model or migration change needed in this plan.
- zh-cn card id format is exact and load-bearing: `id = "{tcg_set_id}-{NNN}_zh-cn"`,
  `tcg_card_id = "{tcg_set_id}-{NNN}"`, `number = "{NNN}"` where `NNN` is the card number
  zero-padded to 3 digits (confirmed live: `SV10-092_zh-cn`). A synthesized row MUST match
  this exactly so `upsert_card` overwrites it in place if TCGdex ever adds native data for
  this scheme.
- No price fields — this source has none. Leave all `price_*` columns unset (null).
- No HP/attacks/weakness/resistance/retreat/illustrator/dex_ids in this pass — explicitly
  deferred per the spec's Goal section (unvalidated type-code mapping risk).
- `docs/superpowers/` and this feature stay on the local `deploy/public-binders` branch;
  never PR'd upstream — both by license (non-commercial/no-redistribution) and precedent.
- Provider constant is the string `"ptcg-chs"`. Sanity caps default per-set 400, total 5000
  (headroom above the largest known set's 259 unique numbers; not raised for bulk use in
  this pass — see spec's Out-of-scope).
- Dataset URL: `https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/ptcg_chs_infos.json`.
  Top-level shape: `{"dict": {...}, "collections": [...]}`; each collection has
  `commodityCode` (== TCGdex `tcg_set_id`, e.g. `"CSV9.5C"`) and a `cards` list; each card
  has `name`, `details: {cardName, collectionNumber, rarityText, ...}`, `image` (a relative
  path like `"img/482/0.png"`, joined onto
  `https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/` to get the full URL).

---

### Task 1: `chs_client` — fetch, cache, and look up a collection by commodity code

**Files:**
- Create: `backend/services/chs_client.py`
- Test: `backend/tests/test_chs_client.py`

**Interfaces:**
- Produces: `chs_client.CHSDatasetError` (exception), `chs_client.get_collection(commodity_code: str) -> dict | None`, `chs_client.reset_cache() -> None`, `chs_client.IMAGE_BASE_URL` (str constant), `chs_client._get_json()` (the network seam tests stub).
- Consumes: nothing from other tasks.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_client.py
import unittest

try:
    from services import chs_client
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class CHSClientTests(unittest.TestCase):
    def setUp(self):
        self._orig = chs_client._get_json
        chs_client.reset_cache()

    def tearDown(self):
        chs_client._get_json = self._orig
        chs_client.reset_cache()

    def _stub(self, payload):
        chs_client._get_json = lambda: payload

    def test_get_collection_finds_matching_commodity_code(self):
        self._stub({"dict": {}, "collections": [
            {"commodityCode": "CSV9.5C", "name": "太晶盛聚", "cards": [{"name": "蛋蛋"}]},
            {"commodityCode": "CSV9C", "name": "other", "cards": []},
        ]})
        collection = chs_client.get_collection("CSV9.5C")
        self.assertEqual(collection["name"], "太晶盛聚")

    def test_get_collection_returns_none_when_not_found(self):
        self._stub({"dict": {}, "collections": []})
        self.assertIsNone(chs_client.get_collection("NOPE"))

    def test_dataset_is_fetched_once_and_cached(self):
        calls = []
        def counting_fetch():
            calls.append(1)
            return {"dict": {}, "collections": [{"commodityCode": "A", "cards": []}]}
        chs_client._get_json = counting_fetch
        chs_client.get_collection("A")
        chs_client.get_collection("A")
        chs_client.get_collection("MISSING")
        self.assertEqual(len(calls), 1)

    def test_reset_cache_forces_refetch(self):
        calls = []
        def counting_fetch():
            calls.append(1)
            return {"dict": {}, "collections": []}
        chs_client._get_json = counting_fetch
        chs_client.get_collection("A")
        chs_client.reset_cache()
        chs_client.get_collection("A")
        self.assertEqual(len(calls), 2)

    def test_missing_collections_list_raises(self):
        self._stub({"dict": {}})
        with self.assertRaises(chs_client.CHSDatasetError):
            chs_client.get_collection("A")

    def test_http_status_error_wrapped(self):
        import httpx
        def fake_get(url, timeout=None):
            return httpx.Response(status_code=500, request=httpx.Request("GET", url))
        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(chs_client.CHSDatasetError):
                chs_client._get_json()
        finally:
            httpx.get = orig_get

    def test_image_base_url_is_the_raw_github_repo_root(self):
        self.assertEqual(
            chs_client.IMAGE_BASE_URL,
            "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main",
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run:
`docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_client -v`

Expected: FAIL / ERROR — `ModuleNotFoundError: No module named 'services.chs_client'` (or the test collects 0 tests if `DEPS` guard trips — either is the expected "fails because it doesn't exist yet" state).

- [ ] **Step 3: Write minimal implementation**

```python
# backend/services/chs_client.py
"""Minimal client for the PTCG-CHS-Datasets GitHub JSON, a free no-auth mirror of the
official Simplified Chinese Pokemon TCG card database.

Used as a failsafe source for zh-cn "C"-scheme sets TCGdex has no card data for at all
(e.g. CSV9.5C). See docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md.

The dataset's own README restricts use to non-commercial, academic, or research purposes
with no redistribution — this stays deploy-branch-only and is never PR'd upstream.

All network access goes through the single _get_json seam so tests can stub it. The
dataset is ~27MB covering every set; fetched and cached once per process. reset_cache()
drops the cache (used by tests, and safe to call between runs for a fresher copy).
"""

from __future__ import annotations

import httpx

_DATASET_URL = "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/ptcg_chs_infos.json"
IMAGE_BASE_URL = "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main"
_TIMEOUT_SECONDS = 60  # ~27MB download

_cached_dataset: dict | None = None


class CHSDatasetError(Exception):
    """Raised when the CHS dataset is unreachable or has an unexpected shape."""


def _get_json() -> dict:
    try:
        resp = httpx.get(_DATASET_URL, timeout=_TIMEOUT_SECONDS)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CHSDatasetError(f"CHS dataset request failed: {exc}") from exc


def reset_cache() -> None:
    global _cached_dataset
    _cached_dataset = None


def _dataset() -> dict:
    global _cached_dataset
    if _cached_dataset is None:
        payload = _get_json()
        collections = payload.get("collections") if isinstance(payload, dict) else None
        if not isinstance(collections, list):
            raise CHSDatasetError("CHS dataset response had no collections list")
        _cached_dataset = payload
    return _cached_dataset


def get_collection(commodity_code: str) -> dict | None:
    """Return the collection dict whose commodityCode matches, or None."""
    for collection in _dataset().get("collections", []):
        if collection.get("commodityCode") == commodity_code:
            return collection
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_client -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/chs_client.py backend/tests/test_chs_client.py
git commit -m "Add chs_client: fetch/cache the PTCG-CHS-Datasets JSON

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 2: `chs_backfill` helpers — number normalization, rarity mapping, variant-tier detection, grouping

**Files:**
- Create: `backend/services/chs_backfill.py`
- Test: `backend/tests/test_chs_backfill_helpers.py`

**Interfaces:**
- Consumes: nothing (pure functions, no DB/network).
- Produces: `chs_backfill.PROVIDER` (`"ptcg-chs"`), `chs_backfill.DEFAULT_PER_SET_CAP` (400), `chs_backfill.DEFAULT_TOTAL_CAP` (5000), `chs_backfill.normalize_number(value) -> tuple[int, str] | None`, `chs_backfill.map_rarity(rarity_text) -> str`, `chs_backfill.variant_key_for_rarity_text(rarity_text) -> str`, `chs_backfill.group_cards_by_number(cards: list[dict]) -> dict[str, list[dict]]`.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_backfill_helpers.py
import unittest

try:
    from services import chs_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BackfillHelperTests(unittest.TestCase):
    def test_normalize_number_pads_to_three(self):
        self.assertEqual(bf.normalize_number("001/208"), (1, "001"))
        self.assertEqual(bf.normalize_number("162/190"), (162, "162"))
        self.assertEqual(bf.normalize_number("360"), (360, "360"))

    def test_normalize_number_rejects_junk(self):
        self.assertIsNone(bf.normalize_number(""))
        self.assertIsNone(bf.normalize_number("N/A"))
        self.assertIsNone(bf.normalize_number(None))

    def test_map_rarity_common_uncommon_rare_tiers(self):
        for text in ("C", "C★", "C★★"):
            self.assertEqual(bf.map_rarity(text), "Common")
        for text in ("U", "U★", "U★★"):
            self.assertEqual(bf.map_rarity(text), "Uncommon")
        for text in ("R", "R★", "R★★"):
            self.assertEqual(bf.map_rarity(text), "Rare")

    def test_map_rarity_double_rare(self):
        self.assertEqual(bf.map_rarity("RR"), "Double rare")

    def test_map_rarity_high_tiers_fall_back_to_rare(self):
        for text in ("SR", "SAR", "UR", "ACE"):
            self.assertEqual(bf.map_rarity(text), "Rare")

    def test_map_rarity_unknown_falls_back_to_none(self):
        self.assertEqual(bf.map_rarity("SOMETHING NEW"), "None")
        self.assertEqual(bf.map_rarity(None), "None")

    def test_variant_key_for_rarity_text_counts_trailing_stars(self):
        self.assertEqual(bf.variant_key_for_rarity_text("C"), "normal")
        self.assertEqual(bf.variant_key_for_rarity_text("C★"), "reverse")
        self.assertEqual(bf.variant_key_for_rarity_text("C★★"), "holo")
        self.assertEqual(bf.variant_key_for_rarity_text("RR"), "normal")
        self.assertEqual(bf.variant_key_for_rarity_text(None), "normal")

    def test_group_cards_by_number(self):
        cards = [
            {"details": {"collectionNumber": "001/208", "rarityText": "C"}},
            {"details": {"collectionNumber": "001/208", "rarityText": "C★"}},
            {"details": {"collectionNumber": "002/208", "rarityText": "U"}},
            {"details": {"collectionNumber": "", "rarityText": "C"}},  # unparsable -> ignored
        ]
        grouped = bf.group_cards_by_number(cards)
        self.assertEqual(len(grouped["001"]), 2)
        self.assertEqual(len(grouped["002"]), 1)
        self.assertNotIn("", grouped)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_backfill_helpers -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'services.chs_backfill'`

- [ ] **Step 3: Write minimal implementation**

```python
# backend/services/chs_backfill.py
"""Fill zh-cn "C"-scheme sets TCGdex has no card data for at all, from
PTCG-CHS-Datasets (a Simplified Chinese card database mirror on GitHub).

Inserts card numbers as borrowed rows tagged data_source_provider='ptcg-chs'. Never
touches native rows or set metadata. Minimal field scope by design: name, number, rarity,
image, variant flags only — no price/attack/HP data, see
docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md for why.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from models import Card, Set
from services import chs_client
from services.card_upsert import upsert_card

logger = logging.getLogger(__name__)

PROVIDER = "ptcg-chs"
DEFAULT_PER_SET_CAP = 400
DEFAULT_TOTAL_CAP = 5000

# Source rarityText -> the app's existing (coarse) zh-cn rarity vocabulary.
_RARITY_MAP = {
    "C": "Common", "C★": "Common", "C★★": "Common",
    "U": "Uncommon", "U★": "Uncommon", "U★★": "Uncommon",
    "R": "Rare", "R★": "Rare", "R★★": "Rare",
    "RR": "Double rare",
    "SR": "Rare", "SAR": "Rare", "UR": "Rare", "ACE": "Rare",
}


def normalize_number(value) -> tuple[int, str] | None:
    """'162/190' -> (162, '162'); '7/190' -> (7, '007'); junk -> None."""
    if value is None:
        return None
    head = str(value).split("/", 1)[0].strip()
    if not head.isdigit():
        return None
    n = int(head)
    return n, f"{n:03d}"


def map_rarity(rarity_text) -> str:
    return _RARITY_MAP.get(str(rarity_text or ""), "None")


def variant_key_for_rarity_text(rarity_text) -> str:
    """Trailing star count on the tier string -> our 3-bucket variant key."""
    text = str(rarity_text or "")
    star_count = len(text) - len(text.rstrip("★"))
    if star_count >= 2:
        return "holo"
    if star_count == 1:
        return "reverse"
    return "normal"


def group_cards_by_number(cards: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for card in cards:
        parsed = normalize_number(card.get("details", {}).get("collectionNumber"))
        if parsed is not None:
            grouped[parsed[1]].append(card)
    return dict(grouped)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_backfill_helpers -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/chs_backfill.py backend/tests/test_chs_backfill_helpers.py
git commit -m "Add chs_backfill helpers: number/rarity/variant mapping

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 3: `build_borrowed_card` — fold a card number's rarity-tier rows into one Card row

**Files:**
- Modify: `backend/services/chs_backfill.py` (append)
- Test: `backend/tests/test_chs_build_card.py`

**Interfaces:**
- Consumes: `chs_client.IMAGE_BASE_URL` (Task 1), `map_rarity`, `variant_key_for_rarity_text` (Task 2).
- Produces: `chs_backfill.build_borrowed_card(set_row, number3: str, cards: list[dict]) -> dict` — an `upsert_card`-ready dict later tasks depend on (`plan_backfill` calls this).

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_build_card.py
import unittest

try:
    from services import chs_backfill as bf
    from models import Card
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _SetRow:
    def __init__(self, tcg_set_id, lang, is_digital=False):
        self.tcg_set_id = tcg_set_id
        self.lang = lang
        self.is_digital = is_digital


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BuildBorrowedCardTests(unittest.TestCase):
    def _card001(self):
        set_row = _SetRow("CSV9.5C", "zh-cn")
        cards = [
            {"name": "蛋蛋", "image": "img/482/0.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C"}},
            {"name": "蛋蛋", "image": "img/482/1.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C★"}},
            {"name": "蛋蛋", "image": "img/482/2.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C★★"}},
        ]
        return bf.build_borrowed_card(set_row, "001", cards)

    def test_identity_and_tag(self):
        card = self._card001()
        self.assertEqual(card["id"], "CSV9.5C-001_zh-cn")
        self.assertEqual(card["tcg_card_id"], "CSV9.5C-001")
        self.assertEqual(card["set_id"], "CSV9.5C")
        self.assertEqual(card["number"], "001")
        self.assertEqual(card["lang"], "zh-cn")
        self.assertEqual(card["name"], "蛋蛋")
        self.assertEqual(card["data_source_provider"], "ptcg-chs")
        self.assertFalse(card["is_custom"])

    def test_rarity_and_variants(self):
        card = self._card001()
        self.assertEqual(card["rarity"], "Common")
        self.assertTrue(card["variants_normal"])
        self.assertTrue(card["variants_reverse"])
        self.assertTrue(card["variants_holo"])

    def test_image_uses_base_normal_row(self):
        card = self._card001()
        self.assertEqual(
            card["images_small"],
            "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/img/482/0.png",
        )
        self.assertEqual(card["images_small"], card["images_large"])

    def test_no_price_fields_set(self):
        card = self._card001()
        for key in card:
            self.assertFalse(key.startswith("price_"), f"unexpected price field {key}")

    def test_card_dict_only_uses_real_columns(self):
        card = self._card001()
        Card(**card)  # must not raise — the strongest guard against a typo'd key

    def test_falls_back_to_first_row_when_no_star_suffixed_tier_present(self):
        # SAR/RR/SR/UR/ACE tiers have no star suffix in the real dataset (confirmed during
        # design: only C/U/R ever appear with a star suffix), so a lone SAR row has 0
        # trailing stars and is treated as the "normal" tier by variant_key_for_rarity_text.
        set_row = _SetRow("CSV9.5C", "zh-cn")
        cards = [
            {"name": "稀有卡", "image": "img/482/9.png",
             "details": {"cardName": "稀有卡", "collectionNumber": "050/208", "rarityText": "SAR"}},
        ]
        card = bf.build_borrowed_card(set_row, "050", cards)
        self.assertEqual(card["name"], "稀有卡")
        self.assertEqual(card["rarity"], "Rare")
        self.assertTrue(card["variants_normal"])
        self.assertFalse(card["variants_holo"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_build_card -v`
Expected: FAIL — `AttributeError: module 'services.chs_backfill' has no attribute 'build_borrowed_card'`

- [ ] **Step 3: Write minimal implementation**

Append to `backend/services/chs_backfill.py`:

```python
def build_borrowed_card(set_row, number3: str, cards: list[dict]) -> dict:
    """Fold one card number's rarity-tier rows into a single upsert-ready dict."""
    tcg_set_id = set_row.tcg_set_id
    lang = set_row.lang or "zh-cn"
    tcg_card_id = f"{tcg_set_id}-{number3}"
    card: dict = {
        "id": f"{tcg_card_id}_{lang}",
        "tcg_card_id": tcg_card_id,
        "set_id": tcg_set_id,
        "number": number3,
        "lang": lang,
        "is_custom": False,
        "is_digital": bool(getattr(set_row, "is_digital", False)),
        "data_source_provider": PROVIDER,
        "variants_normal": False,
        "variants_reverse": False,
        "variants_holo": False,
    }

    base_row = None
    for row in cards:
        details = row.get("details", {}) or {}
        key = variant_key_for_rarity_text(details.get("rarityText"))
        card[f"variants_{key}"] = True
        if key == "normal":
            base_row = row

    base_row = base_row or (cards[0] if cards else {})
    details = base_row.get("details", {}) or {}
    card["name"] = details.get("cardName") or base_row.get("name") or tcg_card_id
    card["rarity"] = map_rarity(details.get("rarityText"))

    image_path = base_row.get("image")
    if image_path:
        image_url = f"{chs_client.IMAGE_BASE_URL}/{image_path}"
        card["images_small"] = image_url
        card["images_large"] = image_url

    return card
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_build_card -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/chs_backfill.py backend/tests/test_chs_build_card.py
git commit -m "Add chs_backfill.build_borrowed_card

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 4: `plan_backfill` — diff source numbers against native numbers for one set

**Files:**
- Modify: `backend/services/chs_backfill.py` (append)
- Test: `backend/tests/test_chs_plan.py`

**Interfaces:**
- Consumes: `chs_client.CHSDatasetError`, `group_cards_by_number`, `build_borrowed_card` (Tasks 1–3).
- Produces: `chs_backfill.BackfillPlan` (dataclass: `set_db_id: str`, `tcg_set_id: str`, `cards: list[dict]`, `skipped_reason: str | None`), `chs_backfill.plan_backfill(db: Session, set_row: Set, *, client=chs_client) -> BackfillPlan` — `apply_backfill` (Task 5) depends on this exact signature and the `client` keyword for test injection.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_plan.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import chs_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, collections_by_code):
        self._collections = collections_by_code
    def get_collection(self, commodity_code):
        return self._collections.get(commodity_code)


def _collection(numbers):
    cards = [
        {"name": f"Card {n}", "image": f"img/1/{n}.png",
         "details": {"cardName": f"Card {n}", "collectionNumber": f"{n:03d}/208", "rarityText": "C"}}
        for n in numbers
    ]
    return {"commodityCode": "CSV9.5C", "cards": cards}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class PlanBackfillTests(unittest.TestCase):
    def _session_with_set(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="CSV9.5C_zh-cn", tcg_set_id="CSV9.5C", name="太晶盛聚", lang="zh-cn", total=208))
        # One native card already present: 001.
        db.add(Card(id="CSV9.5C-001_zh-cn", tcg_card_id="CSV9.5C-001", name="native",
                     set_id="CSV9.5C", number="001", lang="zh-cn"))
        db.commit()
        return db

    def test_plans_only_missing_numbers(self):
        db = self._session_with_set()
        client = _FakeClient({"CSV9.5C": _collection([1, 2])})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNone(plan.skipped_reason)
        numbers = [c["number"] for c in plan.cards]
        self.assertEqual(numbers, ["002"])  # 001 already native -> skipped

    def test_no_matching_collection_is_skipped(self):
        db = self._session_with_set()
        client = _FakeClient({})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])

    def test_fetch_failure_is_skipped_not_raised(self):
        db = self._session_with_set()
        class _Boom(_FakeClient):
            def get_collection(self, commodity_code):
                raise bf.chs_client.CHSDatasetError("boom")
        client = _Boom({})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_plan -v`
Expected: FAIL — `AttributeError: module 'services.chs_backfill' has no attribute 'plan_backfill'`

- [ ] **Step 3: Write minimal implementation**

Append to `backend/services/chs_backfill.py`:

```python
@dataclass
class BackfillPlan:
    set_db_id: str
    tcg_set_id: str
    cards: list[dict] = field(default_factory=list)
    skipped_reason: str | None = None


def _native_numbers(db: Session, tcg_set_id: str, lang: str) -> set[str]:
    rows = db.query(Card.number).filter(
        Card.set_id == tcg_set_id,
        Card.lang == lang,
        Card.data_source_provider.is_(None),
    ).all()
    return {str(r[0]) for r in rows if r[0] is not None}


def plan_backfill(db: Session, set_row: Set, *, client=chs_client) -> BackfillPlan:
    plan = BackfillPlan(set_db_id=set_row.id, tcg_set_id=set_row.tcg_set_id)
    lang = set_row.lang or "zh-cn"
    try:
        collection = client.get_collection(set_row.tcg_set_id)
    except chs_client.CHSDatasetError as exc:
        plan.skipped_reason = f"CHS dataset unavailable: {exc}"
        return plan

    if collection is None:
        plan.skipped_reason = f"no CHS collection found for commodityCode {set_row.tcg_set_id!r}"
        return plan

    native = _native_numbers(db, set_row.tcg_set_id, lang)
    grouped = group_cards_by_number(collection.get("cards", []))
    for number3 in sorted(grouped, key=lambda s: int(s)):
        if number3 in native:
            continue
        plan.cards.append(build_borrowed_card(set_row, number3, grouped[number3]))
    return plan
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_plan -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/chs_backfill.py backend/tests/test_chs_plan.py
git commit -m "Add chs_backfill.plan_backfill

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 5: `apply_backfill` — write planned cards with dry-run/cap/idempotency guards

**Files:**
- Modify: `backend/services/chs_backfill.py` (append)
- Test: `backend/tests/test_chs_apply.py`

**Interfaces:**
- Consumes: `plan_backfill`, `BackfillPlan`, `chs_client.CHSDatasetError`, `card_upsert.upsert_card` (Task 4 + existing).
- Produces: `chs_backfill.apply_backfill(db: Session, set_row: Set, *, dry_run: bool = True, per_set_cap: int = DEFAULT_PER_SET_CAP, total_cap: int = DEFAULT_TOTAL_CAP, inserted_so_far: int = 0, client=chs_client) -> dict` (keys: `set`, `planned`, `inserted`, `skipped_existing`, `skipped_reason`, `dry_run`) — the CLI runner (Task 6) depends on this exact return shape.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_apply.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import chs_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, collection):
        self._collection = collection
    def get_collection(self, commodity_code):
        return self._collection


def _collection(numbers):
    cards = [
        {"name": f"Card {n}", "image": f"img/1/{n}.png",
         "details": {"cardName": f"Card {n}", "collectionNumber": f"{n:03d}/208", "rarityText": "C"}}
        for n in numbers
    ]
    return {"commodityCode": "CSV9.5C", "cards": cards}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class ApplyBackfillTests(unittest.TestCase):
    def _setup(self, numbers=(2, 3)):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="CSV9.5C_zh-cn", tcg_set_id="CSV9.5C", name="太晶盛聚", lang="zh-cn", total=208))
        db.commit()
        client = _FakeClient(_collection(numbers))
        return db, client

    def test_dry_run_writes_nothing(self):
        db, client = self._setup()
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=True, client=client)
        self.assertEqual(result["planned"], 2)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(db.query(Card).count(), 0)

    def test_apply_inserts_missing(self):
        db, client = self._setup()
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 2)
        row = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertEqual(row.data_source_provider, "ptcg-chs")

    def test_rerun_is_idempotent(self):
        db, client = self._setup()
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped_existing"], 2)
        self.assertEqual(db.query(Card).count(), 2)

    def test_per_set_cap_raises(self):
        db, client = self._setup(numbers=tuple(range(2, 12)))
        with self.assertRaises(bf.chs_client.CHSDatasetError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, per_set_cap=5, client=client)

    def test_total_cap_midloop_leaves_no_dangling_rows(self):
        db, client = self._setup(numbers=(2, 3, 4))
        with self.assertRaises(bf.chs_client.CHSDatasetError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, total_cap=1, client=client)
        db.commit()
        self.assertEqual(db.query(Card).count(), 0)

    def test_native_row_reconciles_a_borrowed_row_on_later_upsert(self):
        db, client = self._setup(numbers=(2,))
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        borrowed = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertEqual(borrowed.data_source_provider, "ptcg-chs")
        # A later native TCGdex sync upserts the same id without a provider tag.
        from services.card_upsert import upsert_card
        upsert_card(db, {"id": "CSV9.5C-002_zh-cn", "tcg_card_id": "CSV9.5C-002",
                          "name": "native name", "set_id": "CSV9.5C", "number": "002", "lang": "zh-cn"})
        db.commit()
        reconciled = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertIsNone(reconciled.data_source_provider)
        self.assertEqual(reconciled.name, "native name")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_apply -v`
Expected: FAIL — `AttributeError: module 'services.chs_backfill' has no attribute 'apply_backfill'`

- [ ] **Step 3: Write minimal implementation**

Append to `backend/services/chs_backfill.py`:

```python
def apply_backfill(db: Session, set_row: Set, *, dry_run: bool = True,
                   per_set_cap: int = DEFAULT_PER_SET_CAP, total_cap: int = DEFAULT_TOTAL_CAP,
                   inserted_so_far: int = 0, client=chs_client) -> dict:
    plan = plan_backfill(db, set_row, client=client)
    result = {
        "set": set_row.id, "planned": len(plan.cards), "inserted": 0,
        "skipped_existing": 0, "skipped_reason": plan.skipped_reason, "dry_run": dry_run,
    }
    if plan.skipped_reason or not plan.cards:
        return result

    if len(plan.cards) > per_set_cap:
        raise chs_client.CHSDatasetError(
            f"{set_row.id}: {len(plan.cards)} planned exceeds per-set cap {per_set_cap}; aborting")

    existing_ids = {
        r[0] for r in db.query(Card.id).filter(
            Card.id.in_([c["id"] for c in plan.cards])).all()
    }
    to_insert_count = 0
    for card in plan.cards:
        if card["id"] in existing_ids:
            result["skipped_existing"] += 1
            continue
        to_insert_count += 1
        if inserted_so_far + to_insert_count > total_cap:
            db.rollback()
            raise chs_client.CHSDatasetError(
                f"total insert cap {total_cap} reached while backfilling {set_row.id}; aborting")
        if not dry_run:
            upsert_card(db, card)
            result["inserted"] += 1

    if not dry_run and result["inserted"]:
        db.commit()
    return result
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_apply -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/chs_backfill.py backend/tests/test_chs_apply.py
git commit -m "Add chs_backfill.apply_backfill

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 6: CLI runner — `scripts/backfill_chs.py`

**Files:**
- Create: `backend/scripts/backfill_chs.py`
- Test: `backend/tests/test_chs_script.py`

**Interfaces:**
- Consumes: `chs_backfill.apply_backfill`, `chs_backfill.DEFAULT_PER_SET_CAP`, `chs_backfill.DEFAULT_TOTAL_CAP`, `chs_client` (Tasks 1–5).
- Produces: `backfill_chs.run(db, *, set_id=None, all_empty_chs=False, dry_run=True, per_set_cap=..., total_cap=..., client=chs_client) -> list[dict]`, `backfill_chs.main() -> int`, `backfill_chs.SessionLocal` (re-exported from `database`, mirrors `backfill_tcgcsv.py` exactly so the same "refuse to open a session without `--yes`" test pattern applies) — the API endpoint (Task 7) imports `run` from here.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_chs_script.py
import unittest
import sys

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from scripts import backfill_chs
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def get_collection(self, commodity_code):
        return {"commodityCode": "CSV9.5C", "cards": [
            {"name": "Card 2", "image": "img/1/2.png",
             "details": {"cardName": "Card 2", "collectionNumber": "002/208", "rarityText": "C"}},
        ]}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class BackfillScriptTests(unittest.TestCase):
    def _db(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="CSV9.5C_zh-cn", tcg_set_id="CSV9.5C", name="太晶盛聚", lang="zh-cn", total=208))
        db.commit()
        return db

    def test_run_single_set_dry_run(self):
        db = self._db()
        results = backfill_chs.run(db, set_id="CSV9.5C_zh-cn", dry_run=True, client=_FakeClient())
        self.assertEqual(results[0]["planned"], 1)
        self.assertEqual(db.query(Card).count(), 0)

    def test_run_all_empty_chs_applies(self):
        db = self._db()
        results = backfill_chs.run(db, all_empty_chs=True, dry_run=False, client=_FakeClient())
        self.assertEqual(sum(r["inserted"] for r in results), 1)
        self.assertEqual(db.query(Card).count(), 1)

    def test_apply_without_yes_returns_2_and_never_opens_db(self):
        orig_argv = sys.argv
        orig_session = backfill_chs.SessionLocal
        def _boom():
            raise AssertionError("SessionLocal must NOT be opened when --apply is used without --yes")
        backfill_chs.SessionLocal = _boom
        sys.argv = ["backfill_chs", "--apply", "--set", "CSV9.5C_zh-cn"]
        try:
            rc = backfill_chs.main()
        finally:
            sys.argv = orig_argv
            backfill_chs.SessionLocal = orig_session
        self.assertEqual(rc, 2)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_script -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.backfill_chs'`

- [ ] **Step 3: Write minimal implementation**

```python
# backend/scripts/backfill_chs.py
"""Admin CLI: backfill missing Simplified Chinese cards from PTCG-CHS-Datasets.

Dry-run by default. Writing requires both --apply and --yes.

Example:
  python -m scripts.backfill_chs --set CSV9.5C_zh-cn --dry-run
  python -m scripts.backfill_chs --all-empty-chs --apply --yes
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import func

from database import SessionLocal
from models import Card, Set
from services import chs_backfill, chs_client


def _empty_chs_sets(db) -> list[Set]:
    native_counts = dict(
        db.query(Card.set_id, func.count(Card.id))
        .filter(Card.lang == "zh-cn", Card.data_source_provider.is_(None))
        .group_by(Card.set_id).all()
    )
    result = []
    for set_row in db.query(Set).filter(Set.lang == "zh-cn").all():
        if set_row.total and native_counts.get(set_row.tcg_set_id, 0) < set_row.total:
            result.append(set_row)
    return result


def run(db, *, set_id: str | None = None, all_empty_chs: bool = False,
        dry_run: bool = True, per_set_cap: int = chs_backfill.DEFAULT_PER_SET_CAP,
        total_cap: int = chs_backfill.DEFAULT_TOTAL_CAP, client=chs_client) -> list[dict]:
    if set_id:
        targets = db.query(Set).filter(Set.id == set_id).all()
    elif all_empty_chs:
        targets = _empty_chs_sets(db)
    else:
        targets = []
    results, inserted_total = [], 0
    for set_row in targets:
        res = chs_backfill.apply_backfill(
            db, set_row, dry_run=dry_run, per_set_cap=per_set_cap,
            total_cap=total_cap, inserted_so_far=inserted_total, client=client)
        inserted_total += res["inserted"]
        results.append(res)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill missing Simplified Chinese cards from PTCG-CHS-Datasets")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", dest="set_id", help="single set DB id, e.g. CSV9.5C_zh-cn")
    group.add_argument("--all-empty-chs", action="store_true", help="all zh-cn sets with fewer native cards than Set.total")
    parser.add_argument("--apply", action="store_true", help="write to the DB (default is dry-run)")
    parser.add_argument("--yes", action="store_true", help="required with --apply to confirm you have a DB backup")
    parser.add_argument("--per-set-cap", type=int, default=chs_backfill.DEFAULT_PER_SET_CAP)
    parser.add_argument("--total-cap", type=int, default=chs_backfill.DEFAULT_TOTAL_CAP)
    args = parser.parse_args()

    if args.apply and not args.yes:
        print("WARNING: --apply writes to the LIVE database. Back it up first, e.g.:\n"
              "  docker exec pokemon-backend sh -c 'PW=$(printf \"%s\" \"$DATABASE_URL\" | "
              "sed -E \"s|.*://[^:]+:([^@]+)@.*|\\1|\"); PGPASSWORD=\"$PW\" pg_dump -h postgres "
              "-U pokemon -d pokemon_tcg -Fc -f /app/backups/pre-chs.dump'\n"
              "Re-run with --apply --yes once backed up.", file=sys.stderr)
        return 2

    db = SessionLocal()
    try:
        results = run(db, set_id=args.set_id, all_empty_chs=args.all_empty_chs,
                      dry_run=not args.apply, per_set_cap=args.per_set_cap, total_cap=args.total_cap)
        print(json.dumps(results, indent=2))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_chs_script -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/backfill_chs.py backend/tests/test_chs_script.py
git commit -m "Add scripts/backfill_chs.py CLI runner

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 7: Admin API endpoint — `POST /sync/backfill-chinese`

**Files:**
- Modify: `backend/api/sync.py`

**Interfaces:**
- Consumes: `backfill_chs.run` (Task 6).
- Produces: `POST /sync/backfill-chinese` (admin-only), request body `{set_id: str | None, all_empty_chs: bool, apply: bool}`, response `{"results": [...]}` — same shape as `backfill_tcgcsv`'s output.

No dedicated test for this task: `POST /sync/backfill-japanese` (the file-for-file precedent
this mirrors) has no route-level test either — the underlying `run`/`apply_backfill`
functions it calls are already fully covered by Tasks 4–6, so this task is a thin,
untested-at-the-route-level wire-up, matching existing repo convention. Verified instead by
live curl in Task 9.

- [ ] **Step 1: Add the import**

In `backend/api/sync.py`, next to the existing TCGCSV import (near line 8):

```python
from scripts.backfill_tcgcsv import run as run_tcgcsv_backfill
from scripts.backfill_chs import run as run_chs_backfill
```

- [ ] **Step 2: Add the request model and route**

Directly below the existing `backfill_japanese` endpoint in `backend/api/sync.py`:

```python
class ChineseBackfillRequest(BaseModel):
    set_id: str | None = None
    all_empty_chs: bool = False
    apply: bool = False


@router.post("/backfill-chinese")
def backfill_chinese(payload: ChineseBackfillRequest,
                     db: Session = Depends(get_db),
                     current_user: User = Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    if not payload.set_id and not payload.all_empty_chs:
        raise HTTPException(status_code=400, detail="Provide set_id or all_empty_chs")
    results = run_chs_backfill(
        db, set_id=payload.set_id, all_empty_chs=payload.all_empty_chs, dry_run=not payload.apply)
    return {"results": results}
```

- [ ] **Step 3: Rebuild the backend image and run the full backend suite to confirm nothing broke**

Run:
```bash
docker compose build backend
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v
```
Expected: all tests pass (the 26 new CHS tests from Tasks 1–6 plus the existing suite).

- [ ] **Step 4: Commit**

```bash
git add backend/api/sync.py
git commit -m "Add POST /sync/backfill-chinese admin endpoint

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 8: Frontend provider label

**Files:**
- Modify: `frontend/src/utils/providerLabel.js`
- Modify: `frontend/src/utils/providerLabel.test.js`

**Interfaces:**
- Produces: `providerLabel("ptcg-chs") === "PTCG-CHS-Datasets"` — `FallbackBadges.jsx` already reads `card.data_source_provider` generically through this function, no other frontend change needed.

- [ ] **Step 1: Write the failing test**

Add to `frontend/src/utils/providerLabel.test.js`:

```javascript
  it('maps ptcg-chs to the PTCG-CHS-Datasets label', () => {
    expect(providerLabel('ptcg-chs')).toBe('PTCG-CHS-Datasets')
  })
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npx vitest run src/utils/providerLabel.test.js`
Expected: FAIL — received `'ptcg-chs'` (the unknown-provider passthrough), expected `'PTCG-CHS-Datasets'`.

- [ ] **Step 3: Write minimal implementation**

```javascript
// frontend/src/utils/providerLabel.js
const LABELS = {
  tcgplayer: 'TCGplayer',
  'ptcg-chs': 'PTCG-CHS-Datasets',
}

export function providerLabel(provider) {
  if (!provider) return ''
  return LABELS[provider] || provider
}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npx vitest run src/utils/providerLabel.test.js`
Expected: PASS (4 tests)

- [ ] **Step 5: Run the full frontend suite to confirm nothing broke, then commit**

```bash
docker run --rm -v "$PWD/frontend":/app -w /app node:20 npm test -- --run
git add frontend/src/utils/providerLabel.js frontend/src/utils/providerLabel.test.js
git commit -m "Add ptcg-chs provider label

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 9: Live verification against `CSV9.5C_zh-cn`, docs update

**Files:**
- Modify: `CLAUDE.md` (untracked, local-only — `git check-ignore -v CLAUDE.md` confirms; edit directly on disk, no commit)

This task exercises the real thing end-to-end against the live deploy container, per the
spec's explicit scope: single-set targeting proven live before `--all-empty-chs` is ever
run.

- [ ] **Step 1: Rebuild and dry-run against the real dataset and real DB**

```bash
docker compose build backend
docker exec pokemon-backend python3 -m scripts.backfill_chs --set CSV9.5C_zh-cn --dry-run
```

Expected: JSON output with `"planned": 259, "inserted": 0, "dry_run": true` (259 = the
unique `collectionNumber` count confirmed earlier in this conversation). If `planned`
differs, stop and investigate before proceeding — do not apply against unexplained numbers.

- [ ] **Step 2: Back up the database**

```bash
docker exec pokemon-backend sh -c '
  PW=$(printf "%s" "$DATABASE_URL" | sed -E "s|.*://[^:]+:([^@]+)@.*|\1|")
  PGPASSWORD="$PW" pg_dump -h postgres -U pokemon -d pokemon_tcg -Fc -f /app/backups/pre-chs-CSV9.5C.dump'
```

Expected: dump file created, no error.

- [ ] **Step 3: Apply for real**

```bash
docker exec pokemon-backend python3 -m scripts.backfill_chs --set CSV9.5C_zh-cn --apply --yes
```

Expected: `"inserted": 259` (or fewer if TCGdex has since added a handful natively —
compare against the dry-run plan count from Step 1; any handled-but-unexpected drop is
fine, an *increase* in planned-vs-inserted mismatch is not and should be investigated).

- [ ] **Step 4: Verify live in the database**

```bash
docker exec pokemon-postgres psql -U pokemon -d pokemon_tcg -c "
SELECT count(*), count(*) FILTER (WHERE data_source_provider = 'ptcg-chs')
FROM cards WHERE set_id = 'CSV9.5C' AND lang = 'zh-cn';"
```

Expected: both counts equal 259 (or the Step 3 inserted count).

- [ ] **Step 5: Verify in the app UI**

Open `https://poke.roberts-clan.site`, navigate to the `CSV9.5C` (太晶盛聚) set page, and
confirm: cards now render with names/images instead of "0 cards", and a card tile shows
the `PTCG-CHS-Datasets` provenance badge (via `FallbackBadges.jsx`).

- [ ] **Step 6: Update CLAUDE.md**

Add a dated entry (mirroring the existing "TCGCSV Japanese-set backfill" entry under Open
work) documenting: the new `chs_backfill` failsafe, its source and license constraint, that
`CSV9.5C` was backfilled live on today's date with 259 cards inserted, and that
`--all-empty-chs` exists but has not been run — the remaining ~53 empty zh-cn sets are a
deliberate follow-up, not an oversight.
