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
