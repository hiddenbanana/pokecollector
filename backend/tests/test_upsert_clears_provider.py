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
