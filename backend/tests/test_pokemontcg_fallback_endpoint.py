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

    def test_consecutive_requests_only_search_network_once(self):
        calls = []

        def fake_search(set_name, number):
            calls.append(1)
            return []

        pokemontcg_fallback._search_cards = fake_search

        response = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/cardback.jpg")
        self.assertEqual(len(calls), 1)

        response2 = images.get_card_image(card_id="base1-4_en", size="large", db=self.db)
        self.assertEqual(response2.status_code, 307)
        self.assertEqual(response2.headers["location"], "/cardback.jpg")
        self.assertEqual(len(calls), 1)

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
