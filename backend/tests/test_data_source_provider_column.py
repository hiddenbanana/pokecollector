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
