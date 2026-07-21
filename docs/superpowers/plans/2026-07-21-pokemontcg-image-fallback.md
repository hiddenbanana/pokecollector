# pokemontcg.io Live Image Fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a card has no image from any existing source, query pokemontcg.io (English-language cards only, no API key) as a last-resort live fallback, persisting hits and misses so the external API is only ever called once per card.

**Architecture:** A new `backend/services/pokemontcg_fallback.py` owns all pokemontcg.io network I/O and the read/write logic against `Card.custom_image_url` / a new `Card.pokemontcg_checked_at` column. `backend/api/images.py`'s existing `get_card_image()` calls it exactly once, at the point where it currently falls through to the placeholder, and treats a hit exactly like a pre-existing `custom_image_url` (no changes to the existing fetch/cache/security code).

**Tech Stack:** Python 3, FastAPI, SQLAlchemy, httpx (sync client), `unittest` (not pytest — not installed in the backend image), sqlite in-memory for schema/service tests.

## Global Constraints

- No pytest — all tests use `python -m unittest`, run inside the `pokecollector-backend` container with `backend/` bind-mounted (see CLAUDE.md "Backend tests command").
- No Alembic — schema changes are raw idempotent `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements appended to the list in `backend/database.py:_run_migrations`.
- English-only: the fallback must no-op immediately for any `card.lang != "en"`.
- No API key / no Settings UI entry for pokemontcg.io — unauthenticated calls only.
- A confirmed miss (200 OK, no matching card) must permanently stop future lookups for that card (`pokemontcg_checked_at` set, no expiry). A transient failure (timeout/5xx/429/network/parse error) must **not** set that marker — it retries next view.
- Must not alter `_card_back_response()`'s placeholder asset, the set logo/symbol fallback, or the existing `custom_image_url` fetch/cache/security path in `images.py`.
- Follow the existing `services/tcgcsv_client.py` pattern: a single low-level network seam (module-level function) that tests monkeypatch directly, no HTTP mocking library.

---

### Task 1: Add `pokemontcg_checked_at` column to `Card`

**Files:**
- Modify: `backend/models.py` (Card class, after `custom_image_url` at line 77)
- Modify: `backend/database.py:_run_migrations` (migrations list, after line 385)
- Test: `backend/tests/test_pokemontcg_checked_at_column.py` (new)

**Interfaces:**
- Produces: `Card.pokemontcg_checked_at` — `datetime | None` SQLAlchemy column, nullable, no default. `None` means "never checked" (or not applicable); any non-`None` value means "checked, permanently settled" (regardless of whether a URL was found).

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_pokemontcg_checked_at_column.py`:

```python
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
class PokemonTCGCheckedAtColumnTests(unittest.TestCase):
    def _session(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        return sessionmaker(bind=engine, autoflush=False)()

    def test_defaults_to_none(self):
        db = self._session()
        db.add(Card(id="base1-4_en", tcg_card_id="base1-4", name="Charizard",
                     set_id="base1", number="4", lang="en"))
        db.commit()
        row = db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertIsNone(row.pokemontcg_checked_at)

    def test_persists_timestamp(self):
        import datetime
        db = self._session()
        checked = datetime.datetime(2026, 7, 21, 12, 0, 0)
        db.add(Card(id="base1-5_en", tcg_card_id="base1-5", name="Charmeleon",
                     set_id="base1", number="5", lang="en",
                     pokemontcg_checked_at=checked))
        db.commit()
        row = db.query(Card).filter(Card.id == "base1-5_en").first()
        self.assertEqual(row.pokemontcg_checked_at, checked)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run (from repo root):
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_checked_at_column -v
```
Expected: FAIL — `TypeError: 'pokemontcg_checked_at' is an invalid keyword argument for Card` (column doesn't exist yet).

- [ ] **Step 3: Add the column to the model**

In `backend/models.py`, in the `Card` class, right after line 77 (`custom_image_url = Column(String, nullable=True) ...`):

```python
    pokemontcg_checked_at = Column(DateTime, nullable=True)  # Set once pokemontcg.io fallback has been tried (hit or confirmed miss); None = never checked
```

- [ ] **Step 4: Add the migration statement**

In `backend/database.py`, inside `_run_migrations`, add a new entry to the `migrations` list right after line 385 (`"ALTER TABLE binders ADD COLUMN IF NOT EXISTS is_public BOOLEAN DEFAULT FALSE",`), before the `NOT NULL` enforcement block:

```python
        # pokemontcg.io live image fallback: permanent hit/miss marker
        "ALTER TABLE cards ADD COLUMN IF NOT EXISTS pokemontcg_checked_at TIMESTAMP",
```

- [ ] **Step 5: Run test to verify it passes**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_checked_at_column -v
```
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add backend/models.py backend/database.py backend/tests/test_pokemontcg_checked_at_column.py
git commit -m "feat(images): add pokemontcg_checked_at column for image fallback"
```

---

### Task 2: `pokemontcg_fallback` service

**Files:**
- Create: `backend/services/pokemontcg_fallback.py`
- Test: `backend/tests/test_pokemontcg_fallback.py` (new)

**Interfaces:**
- Consumes: `Card.pokemontcg_checked_at` (Task 1), `Card.custom_image_url`, `Card.lang`, `Card.set_id`, `Card.number`, `Card.name` (all `backend/models.py`); `Set.tcg_set_id`, `Set.lang`, `Set.name` (`backend/models.py`); `card_number_matches(stored, requested) -> bool` (`backend/services/card_numbers.py`).
- Produces:
  - `class PokemonTCGError(Exception)` — raised internally by the network seam, never escapes the module.
  - `try_pokemontcg_fallback(db: Session, card: Card) -> str | None` — the only function Task 3 calls. Returns the resolved image URL on a confirmed hit (and has already committed `card.custom_image_url` + `card.pokemontcg_checked_at`), or `None` on a skip / confirmed miss (committed `card.pokemontcg_checked_at` only) / transient failure (nothing committed).

- [ ] **Step 1: Write the failing tests for the low-level client seam**

Create `backend/tests/test_pokemontcg_fallback.py`:

```python
import unittest

try:
    from services import pokemontcg_fallback
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class SearchCardsTests(unittest.TestCase):
    def setUp(self):
        self._orig = pokemontcg_fallback._search_cards

    def tearDown(self):
        pokemontcg_fallback._search_cards = self._orig

    def test_http_error_wrapped(self):
        import httpx

        def fake_get(url, params=None, timeout=None):
            return httpx.Response(status_code=500, request=httpx.Request("GET", url))

        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(pokemontcg_fallback.PokemonTCGError):
                pokemontcg_fallback._real_search_cards("Base Set", "4")
        finally:
            httpx.get = orig_get

    def test_missing_data_key_raises(self):
        import httpx

        def fake_get(url, params=None, timeout=None):
            return httpx.Response(status_code=200, json={}, request=httpx.Request("GET", url))

        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(pokemontcg_fallback.PokemonTCGError):
                pokemontcg_fallback._real_search_cards("Base Set", "4")
        finally:
            httpx.get = orig_get


if __name__ == "__main__":
    unittest.main()
```

Note: the test targets `_real_search_cards` (the actual network call) while `_search_cards` is a module-level alias that `try_pokemontcg_fallback` calls and that later tests monkeypatch directly — this mirrors `tcgcsv_client.py`'s single-seam pattern but keeps the network implementation separately testable for its error-wrapping behavior.

- [ ] **Step 2: Run test to verify it fails**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback -v
```
Expected: FAIL — `ModuleNotFoundError: No module named 'services.pokemontcg_fallback'`.

- [ ] **Step 3: Implement the client seam and matcher**

Create `backend/services/pokemontcg_fallback.py`:

```python
"""Live, per-request image fallback via pokemontcg.io.

Only ever consulted when a card (English-language only — pokemontcg.io has
no meaningful non-English coverage) has no image from any other source. A
confirmed hit or confirmed miss is permanent (Card.pokemontcg_checked_at);
transient failures are not remembered and retry on the next view. All
network access goes through _real_search_cards so tests can stub it.
"""

from __future__ import annotations

import datetime

import httpx
from sqlalchemy.orm import Session

from models import Card, Set
from services.card_numbers import card_number_matches

_BASE_URL = "https://api.pokemontcg.io/v2"
_TIMEOUT_SECONDS = 10


class PokemonTCGError(Exception):
    """Raised when pokemontcg.io is unreachable or returns an unexpected shape."""


def _real_search_cards(set_name: str, number: str) -> list[dict]:
    query = f'set.name:"{set_name}" number:"{number}"'
    try:
        resp = httpx.get(f"{_BASE_URL}/cards", params={"q": query}, timeout=_TIMEOUT_SECONDS)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PokemonTCGError(f"pokemontcg.io request failed: {exc}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise PokemonTCGError("pokemontcg.io response had no data list")
    return data


# Tests monkeypatch this name directly (same pattern as tcgcsv_client._get_json).
_search_cards = _real_search_cards


def _find_match(results: list[dict], name: str, number: str) -> dict | None:
    target_name = (name or "").strip().casefold()
    if not target_name:
        return None
    for entry in results:
        entry_name = str(entry.get("name") or "").strip().casefold()
        if entry_name != target_name:
            continue
        if card_number_matches(entry.get("number"), number):
            return entry
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback -v
```
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add backend/services/pokemontcg_fallback.py backend/tests/test_pokemontcg_fallback.py
git commit -m "feat(images): add pokemontcg.io search client + card matcher"
```

- [ ] **Step 6: Write the failing tests for `try_pokemontcg_fallback`**

Append to `backend/tests/test_pokemontcg_fallback.py` (add a second test class; keep the `try`/`DEPS` import block shared at the top — add `Card`, `Set`, `Base`, sqlalchemy imports to it):

```python
try:
    from services import pokemontcg_fallback
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    DEPS = True
except ModuleNotFoundError:
    DEPS = False
```

(Replace the earlier `try`/`except` import block at the top of the file with this expanded version — there should be only one such block.)

```python
@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class TryPokemonTCGFallbackTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        self.db.add(Set(id="base1_en", tcg_set_id="base1", lang="en", name="Base Set"))
        self.db.commit()
        self._orig_search = pokemontcg_fallback._search_cards

    def tearDown(self):
        pokemontcg_fallback._search_cards = self._orig_search

    def _card(self, **overrides):
        defaults = dict(id="base1-4_en", tcg_card_id="base1-4", name="Charizard",
                         set_id="base1", number="4", lang="en")
        defaults.update(overrides)
        card = Card(**defaults)
        self.db.add(card)
        self.db.commit()
        return card

    def test_confirmed_match_writes_custom_image_url_and_marker(self):
        card = self._card()
        pokemontcg_fallback._search_cards = lambda set_name, number: [
            {"name": "Charizard", "number": "4",
             "images": {"small": "https://images.pokemontcg.io/base1/4.png",
                        "large": "https://images.pokemontcg.io/base1/4_hires.png"}}
        ]
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertEqual(result, "https://images.pokemontcg.io/base1/4_hires.png")
        row = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertEqual(row.custom_image_url, "https://images.pokemontcg.io/base1/4_hires.png")
        self.assertIsNotNone(row.pokemontcg_checked_at)

    def test_confirmed_match_falls_back_to_small_image(self):
        card = self._card()
        pokemontcg_fallback._search_cards = lambda set_name, number: [
            {"name": "Charizard", "number": "4",
             "images": {"small": "https://images.pokemontcg.io/base1/4.png"}}
        ]
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertEqual(result, "https://images.pokemontcg.io/base1/4.png")

    def test_confirmed_miss_writes_marker_only(self):
        card = self._card()
        pokemontcg_fallback._search_cards = lambda set_name, number: []
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        row = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertIsNone(row.custom_image_url)
        self.assertIsNotNone(row.pokemontcg_checked_at)

    def test_name_mismatch_treated_as_miss(self):
        card = self._card()
        pokemontcg_fallback._search_cards = lambda set_name, number: [
            {"name": "Blastoise", "number": "4", "images": {"large": "https://x/4.png"}}
        ]
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        row = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertIsNone(row.custom_image_url)
        self.assertIsNotNone(row.pokemontcg_checked_at)

    def test_non_english_card_skips_lookup_entirely(self):
        card = self._card(id="base1-4_ja", tcg_card_id="base1-4", lang="ja")
        called = []
        pokemontcg_fallback._search_cards = lambda set_name, number: called.append(1) or []
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        self.assertEqual(called, [])
        row = self.db.query(Card).filter(Card.id == "base1-4_ja").first()
        self.assertIsNone(row.pokemontcg_checked_at)

    def test_already_checked_card_skips_lookup_entirely(self):
        import datetime
        card = self._card(pokemontcg_checked_at=datetime.datetime.utcnow())
        called = []
        pokemontcg_fallback._search_cards = lambda set_name, number: called.append(1) or []
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        self.assertEqual(called, [])

    def test_transient_failure_leaves_no_marker(self):
        card = self._card()
        def boom(set_name, number):
            raise pokemontcg_fallback.PokemonTCGError("timeout")
        pokemontcg_fallback._search_cards = boom
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        row = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertIsNone(row.custom_image_url)
        self.assertIsNone(row.pokemontcg_checked_at)

    def test_missing_number_skips_lookup_entirely(self):
        card = self._card(number=None)
        called = []
        pokemontcg_fallback._search_cards = lambda set_name, number: called.append(1) or []
        result = pokemontcg_fallback.try_pokemontcg_fallback(self.db, card)
        self.assertIsNone(result)
        self.assertEqual(called, [])
```

- [ ] **Step 7: Run test to verify it fails**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback -v
```
Expected: FAIL — `AttributeError: module 'services.pokemontcg_fallback' has no attribute 'try_pokemontcg_fallback'`.

- [ ] **Step 8: Implement `try_pokemontcg_fallback`**

Append to `backend/services/pokemontcg_fallback.py`:

```python
def try_pokemontcg_fallback(db: Session, card: Card) -> str | None:
    if card.lang != "en":
        return None
    if card.pokemontcg_checked_at is not None:
        return None
    if not card.set_id or not card.number:
        return None

    card_set = (
        db.query(Set)
        .filter(Set.tcg_set_id == card.set_id, Set.lang == "en")
        .first()
    )
    if card_set is None or not card_set.name:
        return None

    try:
        results = _search_cards(card_set.name, card.number)
    except PokemonTCGError:
        return None

    match = _find_match(results, card.name, card.number)

    card.pokemontcg_checked_at = datetime.datetime.utcnow()

    if match is None:
        db.commit()
        return None

    images = match.get("images") or {}
    image_url = images.get("large") or images.get("small")
    if not image_url:
        db.commit()
        return None

    card.custom_image_url = image_url
    db.commit()
    return image_url
```

- [ ] **Step 9: Run test to verify it passes**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback -v
```
Expected: PASS (all 9 tests across both classes).

- [ ] **Step 10: Commit**

```bash
git add backend/services/pokemontcg_fallback.py backend/tests/test_pokemontcg_fallback.py
git commit -m "feat(images): resolve pokemontcg.io fallback into custom_image_url"
```

---

### Task 3: Wire the fallback into `get_card_image`

**Files:**
- Modify: `backend/api/images.py:150-181` (`get_card_image`)
- Test: `backend/tests/test_pokemontcg_fallback_endpoint.py` (new)

**Interfaces:**
- Consumes: `try_pokemontcg_fallback(db, card) -> str | None` (Task 2, `backend/services/pokemontcg_fallback.py`).

- [ ] **Step 1: Write the failing endpoint-level tests**

Create `backend/tests/test_pokemontcg_fallback_endpoint.py`:

```python
import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from api import images
    from services import pokemontcg_fallback
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class GetCardImageFallbackTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        self.db.add(Set(id="base1_en", tcg_set_id="base1", lang="en", name="Base Set"))
        self.db.add(Card(id="base1-4_en", tcg_card_id="base1-4", name="Charizard",
                          set_id="base1", number="4", lang="en"))
        self.db.commit()
        self._orig_search = pokemontcg_fallback._search_cards
        self._orig_fetch_custom = images._get_or_fetch_custom_image

    def tearDown(self):
        pokemontcg_fallback._search_cards = self._orig_search
        images._get_or_fetch_custom_image = self._orig_fetch_custom

    def test_confirmed_match_serves_fetched_image(self):
        pokemontcg_fallback._search_cards = lambda set_name, number: [
            {"name": "Charizard", "number": "4", "images": {"large": "https://x/4_hires.png"}}
        ]

        captured = {}

        def fake_fetch(db, key, url):
            captured["url"] = url
            return (b"fake-bytes", "image/png")

        images._get_or_fetch_custom_image = fake_fetch

        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(captured["url"], "https://x/4_hires.png")
        self.assertEqual(response.body, b"fake-bytes")

        row = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        self.assertEqual(row.custom_image_url, "https://x/4_hires.png")

    def test_confirmed_miss_falls_back_to_cardback(self):
        pokemontcg_fallback._search_cards = lambda set_name, number: []
        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/cardback.jpg")

    def test_transient_failure_falls_back_to_cardback(self):
        def boom(set_name, number):
            raise pokemontcg_fallback.PokemonTCGError("timeout")
        pokemontcg_fallback._search_cards = boom
        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/cardback.jpg")

    def test_already_checked_card_skips_lookup(self):
        import datetime
        card = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        card.pokemontcg_checked_at = datetime.datetime.utcnow()
        self.db.commit()

        called = []
        pokemontcg_fallback._search_cards = lambda set_name, number: called.append(1) or []

        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(called, [])

    def test_existing_custom_image_url_skips_lookup(self):
        card = self.db.query(Card).filter(Card.id == "base1-4_en").first()
        card.custom_image_url = "https://existing/manual.png"
        self.db.commit()

        called = []
        pokemontcg_fallback._search_cards = lambda set_name, number: called.append(1) or []
        images._get_or_fetch_custom_image = lambda db, key, url: (b"manual-bytes", "image/png")

        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response.body, b"manual-bytes")
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback_endpoint -v
```
Expected: FAIL on `test_confirmed_match_serves_fetched_image` only — the endpoint still returns the cardback redirect unconditionally when there's no image (no fallback call wired in yet), so it never reaches `_get_or_fetch_custom_image` and `captured` stays empty. The other four tests pass by coincidence: they all expect the same "fall back to `/cardback.jpg`" or "skip the call" behavior the endpoint already exhibits today with no pokemontcg.io involvement at all. Confirm `test_confirmed_match_serves_fetched_image` fails before continuing.

- [ ] **Step 3: Wire the fallback call into the endpoint**

In `backend/api/images.py`, add the import near the other `services.*` imports (after line 13):

```python
from services.pokemontcg_fallback import try_pokemontcg_fallback
```

Then modify `get_card_image` (lines 161-167):

```python
    requested_url = card.images_small if size == "small" else card.images_large
    alternate_api_url = card.images_large if size == "small" else card.images_small
    # Manual image URLs are temporary fallbacks only. If any API image is
    # available, prefer that API image over the custom URL.
    url = requested_url or alternate_api_url or card.custom_image_url
    if not url and card.lang == "en" and card.pokemontcg_checked_at is None:
        url = try_pokemontcg_fallback(db, card)
    if not url:
        return _card_back_response()
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest tests.test_pokemontcg_fallback_endpoint -v
```
Expected: PASS (5 tests).

- [ ] **Step 5: Run the full backend test suite to confirm no regressions**

Run:
```
docker run --rm -v "$PWD/backend":/app/backend -w /app/backend pokecollector-backend python -m unittest discover -s tests -v
```
Expected: all tests pass (247 pre-existing + 2 new from Task 1 + 9 new from Task 2 + 5 new from Task 3 = 263).

- [ ] **Step 6: Commit**

```bash
git add backend/api/images.py backend/tests/test_pokemontcg_fallback_endpoint.py
git commit -m "feat(images): wire pokemontcg.io fallback into get_card_image"
```
