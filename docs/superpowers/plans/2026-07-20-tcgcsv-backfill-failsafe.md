# TCGCSV Backfill Failsafe Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin-triggered job that inserts the cards TCGdex is missing from Japanese sets (e.g. SV4a #127–146, #148–167) using TCGplayer data via TCGCSV, as clearly-tagged "borrowed" rows a later native sync overwrites in place.

**Architecture:** A stdlib-simple HTTP client (`tcgcsv_client`) reads TCGplayer's free "Pokemon Japan" mirror; a pure-ish orchestration module (`tcgcsv_backfill`) diffs TCGCSV card numbers against synced native numbers per set, builds borrowed `Card` rows, and inserts only the missing ones via the existing `card_upsert.upsert_card`. A CLI runner and a thin admin endpoint trigger it. Borrowed rows carry a new `data_source_provider='tcgplayer'` tag that `upsert_card` clears when native data arrives.

**Tech Stack:** Python 3, SQLAlchemy, FastAPI, `requests`; backend tests in `unittest` (run in-container); React + Vitest frontend.

## Global Constraints

- Backend tests are **`unittest`, not pytest**. Run in-container:
  `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`
- Every backend test module guards imports with `@unittest.skipUnless(DEPS, ...)` (see existing `backend/tests/test_sync_fallback_duplicate.py`) and builds an in-memory DB via `create_engine("sqlite:///:memory:")` + `Base.metadata.create_all(engine)` + `sessionmaker(bind=engine, autoflush=False)`.
- **No Alembic.** Live-DB schema changes go in `backend/database.py::_run_migrations` as `ALTER TABLE ... ADD COLUMN IF NOT EXISTS ...`; the SQLAlchemy model must also declare the column so in-memory test DBs have it.
- JP card id format is exact and load-bearing: `id = "{tcg_set_id}-{NNN}_{lang}"`, `tcg_card_id = "{tcg_set_id}-{NNN}"`, `number = "{NNN}"` where `NNN` is the card number zero-padded to 3 digits. A synthesized row MUST match what a native TCGdex sync would produce so upsert-by-id overwrites in place.
- Prices from TCGCSV are **USD** and map into the existing `price_tcg_*` USD fields; display-time currency conversion is handled elsewhere — do not convert here.
- `docs/superpowers/` and this feature stay on the local `deploy/public-binders` branch; not for upstream PRs.
- Provider constant is the string `"tcgplayer"`. Sanity caps default per-set 400, total 5000.

---

### Task 1: Add `data_source_provider` column (model + live migration)

**Files:**
- Modify: `backend/models.py` (Card class, near the other `*_source_lang` columns ~line 74–75)
- Modify: `backend/database.py::_run_migrations` (append to the `migrations` list, near the other `cards` ALTERs ~line 141)
- Test: `backend/tests/test_data_source_provider_column.py`

**Interfaces:**
- Produces: `Card.data_source_provider` (nullable `String`), value `"tcgplayer"` on borrowed rows, `NULL` on native rows.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_data_source_provider_column.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class DataSourceProviderColumnTests(unittest.TestCase):
    def _session(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        return sessionmaker(bind=engine, autoflush=False)()

    def test_card_persists_data_source_provider(self):
        db = self._session()
        db.add(Card(id="SV4a-162_ja", tcg_card_id="SV4a-162", name="Letter of Encouragement",
                    set_id="SV4a", number="162", lang="ja", data_source_provider="tcgplayer"))
        db.commit()
        row = db.query(Card).filter(Card.id == "SV4a-162_ja").first()
        self.assertEqual(row.data_source_provider, "tcgplayer")

    def test_default_is_none(self):
        db = self._session()
        db.add(Card(id="SV4a-001_ja", tcg_card_id="SV4a-001", name="Oddish",
                    set_id="SV4a", number="001", lang="ja"))
        db.commit()
        row = db.query(Card).filter(Card.id == "SV4a-001_ja").first()
        self.assertIsNone(row.data_source_provider)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_data_source_provider_column -v`
Expected: FAIL — `TypeError: 'data_source_provider' is an invalid keyword argument for Card`

- [ ] **Step 3: Add the model column**

In `backend/models.py`, in the `Card` class immediately after `data_source_lang = Column(...)`:

```python
    data_source_provider = Column(String, nullable=True)  # 'tcgplayer' when a whole row is borrowed from an external provider; NULL = native
```

- [ ] **Step 4: Add the live-DB migration**

In `backend/database.py`, in the `migrations` list inside `_run_migrations`, next to the other `cards` column adds:

```python
        # TCGCSV backfill: mark whole rows borrowed from an external provider (e.g. tcgplayer)
        "ALTER TABLE cards ADD COLUMN IF NOT EXISTS data_source_provider VARCHAR",
```

- [ ] **Step 5: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_data_source_provider_column -v`
Expected: PASS (2 tests)

- [ ] **Step 6: Commit**

```bash
git add backend/models.py backend/database.py backend/tests/test_data_source_provider_column.py
git commit -m "feat(backfill): add Card.data_source_provider column + migration"
```

---

### Task 2: `upsert_card` clears the provider tag on native overwrite

**Files:**
- Modify: `backend/services/card_upsert.py::upsert_card`
- Test: `backend/tests/test_upsert_clears_provider.py`

**Interfaces:**
- Consumes: `Card.data_source_provider` (Task 1), `upsert_card(db, card_data: dict) -> Card`.
- Produces: contract — a `card_data` dict WITHOUT a `data_source_provider` key is treated as native and clears any existing provider tag; a dict WITH the key keeps that value.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_upsert_clears_provider.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card
    from services.card_upsert import upsert_card
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class UpsertClearsProviderTests(unittest.TestCase):
    def _session(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        return sessionmaker(bind=engine, autoflush=False)()

    def test_native_update_clears_borrowed_provider(self):
        db = self._session()
        upsert_card(db, {"id": "SV4a-162_ja", "tcg_card_id": "SV4a-162", "name": "Letter of Encouragement",
                         "set_id": "SV4a", "number": "162", "lang": "ja", "data_source_provider": "tcgplayer"})
        db.commit()
        # A later native sync payload has no data_source_provider key.
        upsert_card(db, {"id": "SV4a-162_ja", "tcg_card_id": "SV4a-162", "name": "はげましのてがみ",
                         "set_id": "SV4a", "number": "162", "lang": "ja"})
        db.commit()
        row = db.query(Card).filter(Card.id == "SV4a-162_ja").first()
        self.assertIsNone(row.data_source_provider)
        self.assertEqual(row.name, "はげましのてがみ")

    def test_borrowed_insert_keeps_provider(self):
        db = self._session()
        upsert_card(db, {"id": "SV4a-162_ja", "tcg_card_id": "SV4a-162", "name": "Letter of Encouragement",
                         "set_id": "SV4a", "number": "162", "lang": "ja", "data_source_provider": "tcgplayer"})
        db.commit()
        row = db.query(Card).filter(Card.id == "SV4a-162_ja").first()
        self.assertEqual(row.data_source_provider, "tcgplayer")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_upsert_clears_provider -v`
Expected: FAIL — `test_native_update_clears_borrowed_provider` asserts None but the tag persists (update loop only sets keys present in `card_data`).

- [ ] **Step 3: Normalize the key in `upsert_card`**

In `backend/services/card_upsert.py::upsert_card`, immediately after the line `card_data["updated_at"] = datetime.datetime.utcnow()`:

```python
    # A native payload never carries a provider tag; treat its absence as "native"
    # so a later native sync clears a borrowed row's data_source_provider in place.
    card_data.setdefault("data_source_provider", None)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_upsert_clears_provider -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/card_upsert.py backend/tests/test_upsert_clears_provider.py
git commit -m "feat(backfill): clear data_source_provider on native card upsert"
```

---

### Task 3: TCGCSV HTTP client

**Files:**
- Create: `backend/services/tcgcsv_client.py`
- Test: `backend/tests/test_tcgcsv_client.py`

**Interfaces:**
- Produces:
  - `JAPAN_CATEGORY_ID = 85`
  - `class TCGCSVError(Exception)`
  - `list_japan_groups() -> dict[str, int]` — maps upper-cased group abbreviation → `groupId`
  - `get_group_products(group_id: int) -> list[dict]` — raw TCGplayer product dicts
  - `get_group_prices(group_id: int) -> dict[int, dict]` — `productId` → price row dict
  - module-level network seam `_get_json(path: str) -> dict` (tests monkeypatch this)

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_client.py
import unittest

try:
    from services import tcgcsv_client
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class TCGCSVClientTests(unittest.TestCase):
    def setUp(self):
        self._orig = tcgcsv_client._get_json

    def tearDown(self):
        tcgcsv_client._get_json = self._orig

    def test_list_japan_groups_maps_abbrev_to_id(self):
        tcgcsv_client._get_json = lambda path: {"results": [
            {"groupId": 23601, "name": "SV4a: Shiny Treasure ex", "abbreviation": "SV4a"},
            {"groupId": 23600, "name": "SV3a: Raging Surf", "abbreviation": "sv3a"},
        ]}
        groups = tcgcsv_client.list_japan_groups()
        self.assertEqual(groups["SV4A"], 23601)
        self.assertEqual(groups["SV3A"], 23600)

    def test_get_group_products_returns_results(self):
        tcgcsv_client._get_json = lambda path: {"results": [{"productId": 1, "name": "Oddish - 001/190"}]}
        self.assertEqual(tcgcsv_client.get_group_products(23601)[0]["productId"], 1)

    def test_get_group_prices_keys_by_product_id(self):
        tcgcsv_client._get_json = lambda path: {"results": [
            {"productId": 567563, "subTypeName": "Normal", "marketPrice": 0.05},
            {"productId": 577393, "subTypeName": "Holofoil", "marketPrice": 0.63},
        ]}
        prices = tcgcsv_client.get_group_prices(23601)
        self.assertEqual(prices[567563]["marketPrice"], 0.05)
        self.assertEqual(prices[577393]["subTypeName"], "Holofoil")

    def test_missing_results_raises(self):
        tcgcsv_client._get_json = lambda path: {}
        with self.assertRaises(tcgcsv_client.TCGCSVError):
            tcgcsv_client.list_japan_groups()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_client -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'services.tcgcsv_client'`

- [ ] **Step 3: Write the client**

```python
# backend/services/tcgcsv_client.py
"""Minimal client for TCGCSV (tcgcsv.com), a free no-auth mirror of TCGplayer.

Used as a failsafe source for Japanese cards missing from TCGdex. Only the
"Pokemon Japan" category (85) is read. All network access goes through the
single _get_json seam so tests can stub it.
"""

from __future__ import annotations

import logging

import requests

logger = logging.getLogger(__name__)

JAPAN_CATEGORY_ID = 85
_BASE_URL = "https://tcgcsv.com/tcgplayer"
_TIMEOUT_SECONDS = 20


class TCGCSVError(Exception):
    """Raised when TCGCSV is unreachable or returns an unexpected shape."""


def _get_json(path: str) -> dict:
    url = f"{_BASE_URL}/{path}"
    try:
        resp = requests.get(url, timeout=_TIMEOUT_SECONDS)
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise TCGCSVError(f"TCGCSV request failed for {url}: {exc}") from exc


def _results(path: str) -> list[dict]:
    payload = _get_json(path)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise TCGCSVError(f"TCGCSV response for {path} had no results list")
    return results


def list_japan_groups() -> dict[str, int]:
    """Map upper-cased group abbreviation (e.g. 'SV4A') to its TCGplayer groupId."""
    groups: dict[str, int] = {}
    for group in _results(f"{JAPAN_CATEGORY_ID}/groups"):
        abbrev = str(group.get("abbreviation") or "").strip().upper()
        group_id = group.get("groupId")
        if abbrev and isinstance(group_id, int):
            groups[abbrev] = group_id
    return groups


def get_group_products(group_id: int) -> list[dict]:
    return _results(f"{JAPAN_CATEGORY_ID}/{group_id}/products")


def get_group_prices(group_id: int) -> dict[int, dict]:
    prices: dict[int, dict] = {}
    for row in _results(f"{JAPAN_CATEGORY_ID}/{group_id}/prices"):
        product_id = row.get("productId")
        if isinstance(product_id, int):
            prices[product_id] = row
    return prices
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_client -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/tcgcsv_client.py backend/tests/test_tcgcsv_client.py
git commit -m "feat(backfill): add TCGCSV Pokemon-Japan HTTP client"
```

---

### Task 4: Backfill parsing helpers (number, variant, grouping)

**Files:**
- Create: `backend/services/tcgcsv_backfill.py`
- Test: `backend/tests/test_tcgcsv_backfill_helpers.py`

**Interfaces:**
- Produces:
  - `PROVIDER = "tcgplayer"`, `DEFAULT_PER_SET_CAP = 400`, `DEFAULT_TOTAL_CAP = 5000`
  - `normalize_number(value) -> tuple[int, str] | None` — `"162/190"` → `(162, "162")`; `"7/190"` → `(7, "007")`; junk → `None`
  - `product_number(product: dict) -> str | None` — reads `extendedData` "Number" and normalizes to the padded string
  - `variant_key_for_product(product: dict, price_row: dict | None) -> str | None` — one of `"normal" | "reverse" | "holo" | None`
  - `group_products_by_number(products: list[dict]) -> dict[str, list[dict]]` — padded number → products

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_backfill_helpers.py
import unittest

try:
    from services import tcgcsv_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BackfillHelperTests(unittest.TestCase):
    def test_normalize_number_pads_to_three(self):
        self.assertEqual(bf.normalize_number("162/190"), (162, "162"))
        self.assertEqual(bf.normalize_number("7/190"), (7, "007"))
        self.assertEqual(bf.normalize_number("360"), (360, "360"))

    def test_normalize_number_rejects_junk(self):
        self.assertIsNone(bf.normalize_number(""))
        self.assertIsNone(bf.normalize_number("SWSH-Promo"))
        self.assertIsNone(bf.normalize_number(None))

    def test_product_number_from_extended_data(self):
        product = {"extendedData": [{"name": "Number", "value": "162/190"}]}
        self.assertEqual(bf.product_number(product), "162")

    def test_variant_key_from_name_suffix(self):
        self.assertEqual(bf.variant_key_for_product({"name": "Letter of Encouragement (Mirror Holofoil)"}, None), "reverse")
        self.assertEqual(bf.variant_key_for_product({"name": "X (Reverse Holofoil)"}, None), "reverse")
        self.assertEqual(bf.variant_key_for_product({"name": "X (Holofoil)"}, None), "holo")

    def test_variant_key_falls_back_to_subtype(self):
        self.assertEqual(bf.variant_key_for_product({"name": "Oddish - 001/190"}, {"subTypeName": "Normal"}), "normal")
        self.assertEqual(bf.variant_key_for_product({"name": "Pikachu"}, {"subTypeName": "Holofoil"}), "holo")
        self.assertIsNone(bf.variant_key_for_product({"name": "Sealed Box"}, {"subTypeName": "Unopened"}))

    def test_group_products_by_number(self):
        products = [
            {"name": "Letter of Encouragement", "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"name": "Letter of Encouragement (Mirror Holofoil)", "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"name": "Sealed Box"},  # no number -> ignored
        ]
        grouped = bf.group_products_by_number(products)
        self.assertEqual(len(grouped["162"]), 2)
        self.assertNotIn(None, grouped)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_backfill_helpers -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'services.tcgcsv_backfill'`

- [ ] **Step 3: Write the helpers**

```python
# backend/services/tcgcsv_backfill.py
"""Fill TCGdex gaps in Japanese sets from TCGplayer (via TCGCSV).

Inserts ONLY card numbers missing from an already-synced JP set, as borrowed
rows tagged data_source_provider='tcgplayer'. Never touches native rows or set
metadata. See docs/superpowers/specs/2026-07-20-tcgcsv-backfill-failsafe-design.md.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict

logger = logging.getLogger(__name__)

PROVIDER = "tcgplayer"
DEFAULT_PER_SET_CAP = 400
DEFAULT_TOTAL_CAP = 5000

# Product-name parenthetical suffix -> our 3-bucket variant key.
_NAME_SUFFIX_VARIANTS = {
    "reverse holofoil": "reverse",
    "mirror holofoil": "reverse",
    "holofoil": "holo",
}
# TCGCSV price subTypeName -> variant key (fallback when the name has no suffix).
_SUBTYPE_VARIANTS = {
    "normal": "normal",
    "holofoil": "holo",
    "reverse holofoil": "reverse",
    "mirror holofoil": "reverse",
}
_NAME_SUFFIX_RE = re.compile(r"\(([^)]+)\)\s*$")


def normalize_number(value) -> tuple[int, str] | None:
    """'162/190' -> (162, '162'); '7/190' -> (7, '007'); junk -> None."""
    if value is None:
        return None
    head = str(value).split("/", 1)[0].strip()
    if not head.isdigit():
        return None
    n = int(head)
    return n, f"{n:03d}"


def product_number(product: dict) -> str | None:
    for entry in product.get("extendedData", []) or []:
        if str(entry.get("name", "")).strip().lower() == "number":
            parsed = normalize_number(entry.get("value"))
            return parsed[1] if parsed else None
    return None


def variant_key_for_product(product: dict, price_row: dict | None) -> str | None:
    match = _NAME_SUFFIX_RE.search(str(product.get("name", "")))
    if match:
        key = _NAME_SUFFIX_VARIANTS.get(match.group(1).strip().lower())
        if key:
            return key
    subtype = str((price_row or {}).get("subTypeName", "")).strip().lower()
    return _SUBTYPE_VARIANTS.get(subtype)


def group_products_by_number(products: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for product in products:
        number = product_number(product)
        if number is not None:
            grouped[number].append(product)
    return dict(grouped)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_backfill_helpers -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/tcgcsv_backfill.py backend/tests/test_tcgcsv_backfill_helpers.py
git commit -m "feat(backfill): TCGCSV number/variant parsing helpers"
```

---

### Task 5: `build_borrowed_card` — map a number's products to a Card dict

**Files:**
- Modify: `backend/services/tcgcsv_backfill.py`
- Test: `backend/tests/test_tcgcsv_build_card.py`

**Interfaces:**
- Consumes: helpers from Task 4; a `set_row` object exposing `.tcg_set_id`, `.lang`, `.is_digital`.
- Produces: `build_borrowed_card(set_row, number3: str, products: list[dict], prices: dict[int, dict]) -> dict` — a dict shaped for `card_upsert.upsert_card`, with `id`, `tcg_card_id`, `set_id`, `number`, `lang`, `name`, `images_small/large`, variant booleans, `price_tcg_*` + `price_market`/`price_low`, `data_source_provider=PROVIDER`, `is_custom=False`.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_build_card.py
import unittest

try:
    from services import tcgcsv_backfill as bf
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
    def _card162(self):
        set_row = _SetRow("SV4a", "ja")
        products = [
            {"productId": 567563, "name": "Letter of Encouragement",
             "imageUrl": "https://tcgplayer-cdn.tcgplayer.com/product/567563_200w.jpg",
             "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"productId": 577393, "name": "Letter of Encouragement (Mirror Holofoil)",
             "imageUrl": "https://tcgplayer-cdn.tcgplayer.com/product/577393_200w.jpg",
             "extendedData": [{"name": "Number", "value": "162/190"}]},
        ]
        prices = {
            567563: {"productId": 567563, "subTypeName": "Normal", "lowPrice": 0.01, "midPrice": 0.03,
                     "highPrice": 0.5, "marketPrice": 0.05},
            577393: {"productId": 577393, "subTypeName": "Holofoil", "lowPrice": 0.39, "midPrice": 0.6,
                     "highPrice": 2.0, "marketPrice": 0.63},
        }
        return bf.build_borrowed_card(set_row, "162", products, prices)

    def test_identity_and_tag(self):
        card = self._card162()
        self.assertEqual(card["id"], "SV4a-162_ja")
        self.assertEqual(card["tcg_card_id"], "SV4a-162")
        self.assertEqual(card["set_id"], "SV4a")
        self.assertEqual(card["number"], "162")
        self.assertEqual(card["lang"], "ja")
        self.assertEqual(card["name"], "Letter of Encouragement")  # base name, suffix stripped
        self.assertEqual(card["data_source_provider"], "tcgplayer")
        self.assertFalse(card["is_custom"])

    def test_variants_and_prices(self):
        card = self._card162()
        self.assertTrue(card["variants_normal"])
        self.assertTrue(card["variants_reverse"])
        self.assertEqual(card["price_tcg_normal_market"], 0.05)
        self.assertEqual(card["price_tcg_reverse_market"], 0.63)
        # top-level generic price mirrors the normal variant
        self.assertEqual(card["price_market"], 0.05)
        self.assertEqual(card["price_low"], 0.01)
        # image comes from the base (normal) product
        self.assertEqual(card["images_small"], "https://tcgplayer-cdn.tcgplayer.com/product/567563_200w.jpg")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_build_card -v`
Expected: FAIL — `AttributeError: module 'services.tcgcsv_backfill' has no attribute 'build_borrowed_card'`

- [ ] **Step 3: Implement `build_borrowed_card`**

Important: the `price_tcg_*` columns are asymmetric — `normal` has low/mid/high/market but `reverse` and `holo` have only low/mid/market (no `_high`) per `_run_migrations`. `upsert_card`'s insert path does `Card(**card_data)`, which raises on an unknown column, so price keys must be filtered to real columns. Append to `backend/services/tcgcsv_backfill.py`:

```python
from models import Card as _Card

_CARD_COLUMNS = {c.name for c in _Card.__table__.columns}


def _set_if_column(card: dict, column: str, value) -> None:
    if column in _CARD_COLUMNS:
        card[column] = value


def _strip_variant_suffix(name: str) -> str:
    return _NAME_SUFFIX_RE.sub("", str(name or "")).strip()


def build_borrowed_card(set_row, number3: str, products: list[dict], prices: dict[int, dict]) -> dict:
    """Fold one card number's variant products into a single upsert-ready dict."""
    tcg_set_id = set_row.tcg_set_id
    lang = set_row.lang or "en"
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

    normal_product = None
    for product in products:
        price_row = prices.get(product.get("productId"))
        key = variant_key_for_product(product, price_row)
        if key is None:
            continue
        card[f"variants_{key}"] = True
        low = price_row.get("lowPrice") if price_row else None
        mid = price_row.get("midPrice") if price_row else None
        high = price_row.get("highPrice") if price_row else None
        market = price_row.get("marketPrice") if price_row else None
        _set_if_column(card, f"price_tcg_{key}_low", low)
        _set_if_column(card, f"price_tcg_{key}_mid", mid)
        _set_if_column(card, f"price_tcg_{key}_high", high)
        _set_if_column(card, f"price_tcg_{key}_market", market)
        if key == "normal":
            normal_product = product
            card["price_market"] = market
            card["price_low"] = low

    # Name + image: prefer the normal/base product, else the first product.
    base = normal_product or (products[0] if products else {})
    card["name"] = _strip_variant_suffix(base.get("name", "")) or tcg_card_id
    image = base.get("imageUrl")
    card["images_small"] = image
    card["images_large"] = image
    return card
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_build_card -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/tcgcsv_backfill.py backend/tests/test_tcgcsv_build_card.py
git commit -m "feat(backfill): build borrowed Card dict from TCGCSV products"
```

---

### Task 6: `plan_backfill` — alignment guard + missing-number diff

**Files:**
- Modify: `backend/services/tcgcsv_backfill.py`
- Test: `backend/tests/test_tcgcsv_plan.py`

**Interfaces:**
- Consumes: `tcgcsv_client` (Task 3), `build_borrowed_card` (Task 5), a `db` Session, a `Set` row.
- Produces:
  - `class BackfillPlan` with attrs `set_db_id: str`, `tcg_set_id: str`, `cards: list[dict]`, `skipped_reason: str | None`
  - `plan_backfill(db, set_row, *, client=tcgcsv_client) -> BackfillPlan` — `skipped_reason` set (and `cards=[]`) when: no TCGplayer group with a matching abbreviation, or the group fetch fails. Otherwise `cards` = borrowed dicts for numbers present in TCGCSV but absent from native (`data_source_provider IS NULL`) rows of `(tcg_set_id, lang)`, sorted by number.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_plan.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import tcgcsv_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, groups, products, prices):
        self._groups, self._products, self._prices = groups, products, prices
    def list_japan_groups(self):
        return self._groups
    def get_group_products(self, group_id):
        return self._products
    def get_group_prices(self, group_id):
        return self._prices


def _products_for(numbers):
    out = []
    for n in numbers:
        out.append({"productId": n, "name": f"Card {n}",
                    "imageUrl": f"https://cdn/{n}.jpg",
                    "extendedData": [{"name": "Number", "value": f"{n}/190"}]})
    return out


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class PlanBackfillTests(unittest.TestCase):
    def _session_with_set(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="Shiny Treasure ex", lang="ja", total=360))
        # One native card already present: 147.
        db.add(Card(id="SV4a-147_ja", tcg_card_id="SV4a-147", name="native", set_id="SV4a", number="147", lang="ja"))
        db.commit()
        return db

    def test_plans_only_missing_numbers(self):
        db = self._session_with_set()
        prices = {147: {"subTypeName": "Normal", "marketPrice": 1}, 148: {"subTypeName": "Normal", "marketPrice": 2}}
        client = _FakeClient({"SV4A": 23601}, _products_for([147, 148]), prices)
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNone(plan.skipped_reason)
        numbers = [c["number"] for c in plan.cards]
        self.assertEqual(numbers, ["148"])  # 147 already native -> skipped

    def test_alignment_guard_skips_unmatched_set(self):
        db = self._session_with_set()
        client = _FakeClient({"SOMETHINGELSE": 1}, [], {})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])

    def test_fetch_failure_is_skipped_not_raised(self):
        db = self._session_with_set()
        class _Boom(_FakeClient):
            def get_group_products(self, group_id):
                raise bf.tcgcsv_client.TCGCSVError("boom")
        client = _Boom({"SV4A": 23601}, [], {})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_plan -v`
Expected: FAIL — `AttributeError: ... has no attribute 'plan_backfill'`

- [ ] **Step 3: Implement `plan_backfill`**

Add imports at the top of `backend/services/tcgcsv_backfill.py`:

```python
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from models import Card, Set
from services import tcgcsv_client
```

Append:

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


def plan_backfill(db: Session, set_row: Set, *, client=tcgcsv_client) -> BackfillPlan:
    plan = BackfillPlan(set_db_id=set_row.id, tcg_set_id=set_row.tcg_set_id)
    lang = set_row.lang or "en"
    abbrev = str(set_row.tcg_set_id or "").strip().upper()
    try:
        groups = client.list_japan_groups()
    except tcgcsv_client.TCGCSVError as exc:
        plan.skipped_reason = f"TCGCSV groups unavailable: {exc}"
        return plan

    group_id = groups.get(abbrev)
    if group_id is None:
        plan.skipped_reason = f"no TCGplayer Japan group aligned to set id {set_row.tcg_set_id!r}"
        return plan

    try:
        products = client.get_group_products(group_id)
        prices = client.get_group_prices(group_id)
    except tcgcsv_client.TCGCSVError as exc:
        plan.skipped_reason = f"TCGCSV products/prices unavailable for {abbrev}: {exc}"
        return plan

    native = _native_numbers(db, set_row.tcg_set_id, lang)
    grouped = group_products_by_number(products)
    for number3 in sorted(grouped, key=lambda s: int(s)):
        if number3 in native:
            continue
        plan.cards.append(build_borrowed_card(set_row, number3, grouped[number3], prices))
    return plan
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_plan -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/services/tcgcsv_backfill.py backend/tests/test_tcgcsv_plan.py
git commit -m "feat(backfill): plan_backfill with set-id alignment guard + diff"
```

---

### Task 7: `apply_backfill` — idempotent insert, dry-run, caps

**Files:**
- Modify: `backend/services/tcgcsv_backfill.py`
- Test: `backend/tests/test_tcgcsv_apply.py`

**Interfaces:**
- Consumes: `plan_backfill` (Task 6), `card_upsert.upsert_card`.
- Produces: `apply_backfill(db, set_row, *, dry_run=True, per_set_cap=DEFAULT_PER_SET_CAP, total_cap=DEFAULT_TOTAL_CAP, inserted_so_far=0, client=tcgcsv_client) -> dict` returning `{"set": set_row.id, "planned": int, "inserted": int, "skipped_existing": int, "skipped_reason": str|None, "dry_run": bool}`. Only inserts ids not already present; commits once when not dry-run; raises `TCGCSVError` if a cap would be exceeded.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_apply.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import tcgcsv_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, groups, products, prices):
        self._g, self._p, self._pr = groups, products, prices
    def list_japan_groups(self): return self._g
    def get_group_products(self, gid): return self._p
    def get_group_prices(self, gid): return self._pr


def _products_for(numbers):
    return [{"productId": n, "name": f"Card {n}", "imageUrl": f"https://cdn/{n}.jpg",
             "extendedData": [{"name": "Number", "value": f"{n}/190"}]} for n in numbers]


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class ApplyBackfillTests(unittest.TestCase):
    def _setup(self, numbers=(148, 149)):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="Shiny Treasure ex", lang="ja", total=360))
        db.commit()
        prices = {n: {"subTypeName": "Normal", "marketPrice": 1.0, "lowPrice": 0.5} for n in numbers}
        client = _FakeClient({"SV4A": 23601}, _products_for(numbers), prices)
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
        self.assertTrue(db.query(Card).filter(Card.id == "SV4a-148_ja").first().data_source_provider == "tcgplayer")

    def test_rerun_is_idempotent(self):
        db, client = self._setup()
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped_existing"], 2)
        self.assertEqual(db.query(Card).count(), 2)

    def test_per_set_cap_raises(self):
        db, client = self._setup(numbers=tuple(range(148, 158)))
        with self.assertRaises(bf.tcgcsv_client.TCGCSVError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, per_set_cap=5, client=client)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_apply -v`
Expected: FAIL — `AttributeError: ... has no attribute 'apply_backfill'`

- [ ] **Step 3: Implement `apply_backfill`**

Add import at top of `backend/services/tcgcsv_backfill.py`:

```python
from services.card_upsert import upsert_card
```

Append:

```python
def apply_backfill(db: Session, set_row: Set, *, dry_run: bool = True,
                   per_set_cap: int = DEFAULT_PER_SET_CAP, total_cap: int = DEFAULT_TOTAL_CAP,
                   inserted_so_far: int = 0, client=tcgcsv_client) -> dict:
    plan = plan_backfill(db, set_row, client=client)
    result = {
        "set": set_row.id, "planned": len(plan.cards), "inserted": 0,
        "skipped_existing": 0, "skipped_reason": plan.skipped_reason, "dry_run": dry_run,
    }
    if plan.skipped_reason or not plan.cards:
        return result

    if len(plan.cards) > per_set_cap:
        raise tcgcsv_client.TCGCSVError(
            f"{set_row.id}: {len(plan.cards)} planned exceeds per-set cap {per_set_cap}; aborting")

    existing_ids = {
        r[0] for r in db.query(Card.id).filter(
            Card.id.in_([c["id"] for c in plan.cards])).all()
    }
    for card in plan.cards:
        if card["id"] in existing_ids:
            result["skipped_existing"] += 1
            continue
        if inserted_so_far + result["inserted"] + 1 > total_cap:
            raise tcgcsv_client.TCGCSVError(
                f"total insert cap {total_cap} reached while backfilling {set_row.id}; aborting")
        if not dry_run:
            upsert_card(db, card)
        result["inserted"] += 1

    if not dry_run and result["inserted"]:
        db.commit()
    return result
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_apply -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Run the whole backfill test group**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_client tests.test_tcgcsv_backfill_helpers tests.test_tcgcsv_build_card tests.test_tcgcsv_plan tests.test_tcgcsv_apply tests.test_data_source_provider_column tests.test_upsert_clears_provider -v`
Expected: PASS (all)

- [ ] **Step 6: Commit**

```bash
git add backend/services/tcgcsv_backfill.py backend/tests/test_tcgcsv_apply.py
git commit -m "feat(backfill): idempotent apply_backfill with dry-run and caps"
```

---

### Task 8: CLI runner `scripts/backfill_tcgcsv.py`

**Files:**
- Create: `backend/scripts/backfill_tcgcsv.py`
- Test: `backend/tests/test_tcgcsv_script.py`

**Interfaces:**
- Consumes: `apply_backfill` (Task 7).
- Produces: `run(db, *, set_id=None, all_short_ja=False, dry_run=True, client=...) -> list[dict]` (importable, testable) and a `main()` CLI wrapper. `--all-short-ja` targets JP (`lang='ja'`) sets whose native card count is below `Set.total`. `--apply` requires `--yes`.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_tcgcsv_script.py
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from scripts import backfill_tcgcsv
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def list_japan_groups(self): return {"SV4A": 23601}
    def get_group_products(self, gid):
        return [{"productId": 148, "name": "Card 148", "imageUrl": "https://cdn/148.jpg",
                 "extendedData": [{"name": "Number", "value": "148/190"}]}]
    def get_group_prices(self, gid):
        return {148: {"subTypeName": "Normal", "marketPrice": 1.0}}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class BackfillScriptTests(unittest.TestCase):
    def _db(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="Shiny Treasure ex", lang="ja", total=360))
        db.commit()
        return db

    def test_run_single_set_dry_run(self):
        db = self._db()
        results = backfill_tcgcsv.run(db, set_id="SV4a_ja", dry_run=True, client=_FakeClient())
        self.assertEqual(results[0]["planned"], 1)
        self.assertEqual(db.query(Card).count(), 0)

    def test_run_all_short_ja_applies(self):
        db = self._db()
        results = backfill_tcgcsv.run(db, all_short_ja=True, dry_run=False, client=_FakeClient())
        self.assertEqual(sum(r["inserted"] for r in results), 1)
        self.assertEqual(db.query(Card).count(), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_script -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.backfill_tcgcsv'`

- [ ] **Step 3: Write the runner**

```python
# backend/scripts/backfill_tcgcsv.py
"""Admin CLI: backfill missing Japanese cards from TCGplayer (via TCGCSV).

Dry-run by default. Writing requires both --apply and --yes.

Example:
  python -m scripts.backfill_tcgcsv --set SV4a_ja --dry-run
  python -m scripts.backfill_tcgcsv --all-short-ja --apply --yes
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import func

from database import SessionLocal
from models import Card, Set
from services import tcgcsv_backfill, tcgcsv_client


def _short_ja_sets(db) -> list[Set]:
    native_counts = dict(
        db.query(Card.set_id, func.count(Card.id))
        .filter(Card.lang == "ja", Card.data_source_provider.is_(None))
        .group_by(Card.set_id).all()
    )
    result = []
    for set_row in db.query(Set).filter(Set.lang == "ja").all():
        if set_row.total and native_counts.get(set_row.tcg_set_id, 0) < set_row.total:
            result.append(set_row)
    return result


def run(db, *, set_id: str | None = None, all_short_ja: bool = False,
        dry_run: bool = True, per_set_cap: int = tcgcsv_backfill.DEFAULT_PER_SET_CAP,
        total_cap: int = tcgcsv_backfill.DEFAULT_TOTAL_CAP, client=tcgcsv_client) -> list[dict]:
    if set_id:
        targets = db.query(Set).filter(Set.id == set_id).all()
    elif all_short_ja:
        targets = _short_ja_sets(db)
    else:
        targets = []
    results, inserted_total = [], 0
    for set_row in targets:
        res = tcgcsv_backfill.apply_backfill(
            db, set_row, dry_run=dry_run, per_set_cap=per_set_cap,
            total_cap=total_cap, inserted_so_far=inserted_total, client=client)
        inserted_total += res["inserted"]
        results.append(res)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill missing Japanese cards from TCGplayer (TCGCSV)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", dest="set_id", help="single set DB id, e.g. SV4a_ja")
    group.add_argument("--all-short-ja", action="store_true", help="all ja sets with fewer native cards than Set.total")
    parser.add_argument("--apply", action="store_true", help="write to the DB (default is dry-run)")
    parser.add_argument("--yes", action="store_true", help="required with --apply to confirm you have a DB backup")
    parser.add_argument("--per-set-cap", type=int, default=tcgcsv_backfill.DEFAULT_PER_SET_CAP)
    parser.add_argument("--total-cap", type=int, default=tcgcsv_backfill.DEFAULT_TOTAL_CAP)
    args = parser.parse_args()

    if args.apply and not args.yes:
        print("WARNING: --apply writes to the LIVE database. Back it up first, e.g.:\n"
              "  docker exec pokemon-backend sh -c 'PW=$(printf \"%s\" \"$DATABASE_URL\" | "
              "sed -E \"s|.*://[^:]+:([^@]+)@.*|\\1|\"); PGPASSWORD=\"$PW\" pg_dump -h postgres "
              "-U pokemon -d pokemon_tcg -Fc -f /app/backups/pre-tcgcsv.dump'\n"
              "Re-run with --apply --yes once backed up.", file=sys.stderr)
        return 2

    db = SessionLocal()
    try:
        results = run(db, set_id=args.set_id, all_short_ja=args.all_short_ja,
                      dry_run=not args.apply, per_set_cap=args.per_set_cap, total_cap=args.total_cap)
        print(json.dumps(results, indent=2))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_tcgcsv_script -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/backfill_tcgcsv.py backend/tests/test_tcgcsv_script.py
git commit -m "feat(backfill): CLI runner (dry-run default, --apply --yes to write)"
```

---

### Task 9: Expose the provider tag in card JSON + admin endpoint

**Files:**
- Modify: `backend/api/cards.py::_card_to_dict` (~line 78)
- Modify: `backend/api/sets.py` (card dict ~line 277)
- Modify: `backend/api/sync.py` (add an admin endpoint following the existing `role != "admin"` pattern)
- Test: `backend/tests/test_backfill_endpoint.py`

**Interfaces:**
- Consumes: `run(...)` (Task 8), the app's existing admin auth dependency (mirror the top of the other handlers in `backend/api/sync.py`).
- Produces: `POST /api/sync/backfill-japanese` accepting JSON `{"set_id": str|null, "all_short_ja": bool, "apply": bool}`; admin-only; returns `{"results": [...]}`. `data_source_provider` present in both card serializers.

- [ ] **Step 1: Write the failing test (serializer)**

```python
# backend/tests/test_backfill_endpoint.py
import unittest

try:
    from models import Card
    from api.cards import _card_to_dict
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class SerializerTests(unittest.TestCase):
    def test_card_dict_exposes_provider(self):
        card = Card(id="SV4a-162_ja", tcg_card_id="SV4a-162", name="Letter of Encouragement",
                    set_id="SV4a", number="162", lang="ja", data_source_provider="tcgplayer")
        self.assertEqual(_card_to_dict(card)["data_source_provider"], "tcgplayer")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_backfill_endpoint -v`
Expected: FAIL — `KeyError: 'data_source_provider'`

- [ ] **Step 3: Add the field to both serializers**

In `backend/api/cards.py::_card_to_dict`, right after the `"data_source_lang": ...` entry:

```python
        "data_source_provider": getattr(card, "data_source_provider", None),
```

In `backend/api/sets.py`, in the per-card dict right after its `"data_source_lang": ...` entry (~line 277):

```python
            "data_source_provider": getattr(card, "data_source_provider", None),
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_backfill_endpoint -v`
Expected: PASS (1 test)

- [ ] **Step 5: Add the admin endpoint**

`backend/api/sync.py` already imports everything needed at its top — `APIRouter` (as `router`), `HTTPException`, `Depends` (fastapi); `Session` (sqlalchemy.orm); `get_db` (database); `get_current_user` (api.auth); `User` (models). The existing handlers use `current_user: User = Depends(get_current_user)` and `if current_user.role != "admin": raise HTTPException(status_code=403, detail="Admin access required")`. Add only the two new imports below, then the endpoint:

```python
from pydantic import BaseModel
from scripts.backfill_tcgcsv import run as run_tcgcsv_backfill


class JapaneseBackfillRequest(BaseModel):
    set_id: str | None = None
    all_short_ja: bool = False
    apply: bool = False


@router.post("/backfill-japanese")
def backfill_japanese(payload: JapaneseBackfillRequest,
                      db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    if not payload.set_id and not payload.all_short_ja:
        raise HTTPException(status_code=400, detail="Provide set_id or all_short_ja")
    results = run_tcgcsv_backfill(
        db, set_id=payload.set_id, all_short_ja=payload.all_short_ja, dry_run=not payload.apply)
    return {"results": results}
```

- [ ] **Step 6: Run the full backend suite to confirm no regressions**

Run: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`
Expected: PASS (existing 247 + new tests)

- [ ] **Step 7: Commit**

```bash
git add backend/api/cards.py backend/api/sets.py backend/api/sync.py backend/tests/test_backfill_endpoint.py
git commit -m "feat(backfill): expose data_source_provider + admin backfill endpoint"
```

---

### Task 10: Frontend "via TCGplayer" provenance badge

**Files:**
- Modify: `frontend/src/components/FallbackBadges.jsx`
- Test: `frontend/src/components/FallbackBadges.test.jsx` (Vitest)

**Interfaces:**
- Consumes: `card.data_source_provider` from the serializers (Task 9).
- Produces: `FallbackBadges` renders a distinct emerald "TCGplayer" badge when `card.data_source_provider` is set. No i18n keys added — the provider is a proper noun rendered literally.

- [ ] **Step 1: Write the failing test**

```jsx
// frontend/src/components/FallbackBadges.test.jsx
import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'

vi.mock('../contexts/SettingsContext', () => ({
  useSettings: () => ({ t: (k) => k }),
}))

import FallbackBadges from './FallbackBadges'

describe('FallbackBadges provider badge', () => {
  it('shows TCGplayer when data_source_provider is set', () => {
    render(<FallbackBadges card={{ data_source_provider: 'tcgplayer' }} />)
    expect(screen.getByText('TCGplayer')).toBeInTheDocument()
  })

  it('renders nothing when no source markers are present', () => {
    const { container } = render(<FallbackBadges card={{}} />)
    expect(container.firstChild).toBeNull()
  })
})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npm test -- --run FallbackBadges`
Expected: FAIL — "TCGplayer" not found (and the empty-card case currently returns null, which still passes; the first case fails).

- [ ] **Step 3: Add the provider badge**

In `frontend/src/components/FallbackBadges.jsx`:

Change the early-return guard (line 14) to also account for the provider:

```jsx
  const provider = card.data_source_provider
  if (!dataLang && !priceLang && !imageLang && !hasCustomImage && !provider) return null
```

Add a `provider` tone to `badgeClass` (inside the `clsx(...)`, alongside the other tones):

```jsx
    tone === 'provider' && (overlay
      ? 'bg-emerald-950/95 text-emerald-50 border border-emerald-200/80'
      : 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'),
```

Add the badge inside the returned `<div>` (e.g. right after the `dataLang` badge):

```jsx
      {provider && (
        <span
          className={badgeClass('provider')}
          title={`Card data via ${provider === 'tcgplayer' ? 'TCGplayer' : provider}`}
        >
          {provider === 'tcgplayer' ? 'TCGplayer' : provider}
        </span>
      )}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npm test -- --run FallbackBadges`
Expected: PASS (2 tests)

- [ ] **Step 5: Confirm the frontend build still succeeds**

Run: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npm run build`
Expected: build completes without errors.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/FallbackBadges.jsx frontend/src/components/FallbackBadges.test.jsx
git commit -m "feat(backfill): show 'TCGplayer' provenance badge on borrowed cards"
```

---

## Final verification (after all tasks)

- [ ] Full backend suite: `docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v`
- [ ] Frontend tests: `docker run --rm -v "$PWD/frontend":/app -w /app node:20 npm test -- --run`
- [ ] Dry-run against the live catalogue for the specimen set (read-only, no `--apply`):
  `docker exec pokemon-backend python -m scripts.backfill_tcgcsv --set SV4a_ja --dry-run`
  Expected: JSON showing `planned: 40` (the 127–146, 148–167 gap), `inserted: 0`.
- [ ] Only after a DB backup, apply for the specimen set and confirm card 162 appears:
  `docker exec pokemon-backend python -m scripts.backfill_tcgcsv --set SV4a_ja --apply --yes`
  then verify `SV4a-162_ja` exists with `data_source_provider='tcgplayer'`.

## Self-review notes (spec coverage)

- Row richness (full borrowed row, tagged) → Tasks 1,5,9,10.
- Trigger = standalone admin job → Tasks 8,9 (no `full_sync` hook, per scope).
- Gap-fill only, native untouched → Task 6 (`_native_numbers` diff), Task 7 (insert-only-missing).
- Set-id alignment guard → Task 6.
- Safety: dry-run default, `--yes`, caps, idempotency, graceful fetch failure → Tasks 6,7,8.
- USD → `price_tcg_*`, no conversion → Task 5.
- Provenance UI → Tasks 9,10.
- Testing via in-container `unittest` / Vitest → every task.
