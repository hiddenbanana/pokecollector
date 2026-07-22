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
