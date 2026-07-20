import unittest
import sys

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

    def test_apply_without_yes_returns_2_and_never_opens_db(self):
        # If the guard is bypassed, SessionLocal would be called — make that an explicit failure.
        orig_argv = sys.argv
        orig_session = backfill_tcgcsv.SessionLocal
        def _boom():
            raise AssertionError("SessionLocal must NOT be opened when --apply is used without --yes")
        backfill_tcgcsv.SessionLocal = _boom
        sys.argv = ["backfill_tcgcsv", "--apply", "--set", "SV4a_ja"]
        try:
            rc = backfill_tcgcsv.main()
        finally:
            sys.argv = orig_argv
            backfill_tcgcsv.SessionLocal = orig_session
        self.assertEqual(rc, 2)
