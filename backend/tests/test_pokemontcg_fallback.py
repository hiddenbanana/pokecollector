import unittest

try:
    from services import pokemontcg_fallback
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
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

    def test_quote_in_set_name_and_number_stripped_from_query(self):
        import httpx

        captured = {}

        def fake_get(url, params=None, timeout=None):
            captured["params"] = params
            return httpx.Response(status_code=200, json={"data": []}, request=httpx.Request("GET", url))

        orig_get = httpx.get
        httpx.get = fake_get
        try:
            pokemontcg_fallback._real_search_cards('Team "Rocket" Set', '4"')
        finally:
            httpx.get = orig_get

        query = captured["params"]["q"]
        self.assertEqual(query, 'set.name:"Team Rocket Set" number:"4"')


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


if __name__ == "__main__":
    unittest.main()
