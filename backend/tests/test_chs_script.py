import unittest
import sys

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from scripts import backfill_chs
    from services import chs_client
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def get_collection(self, commodity_code):
        return {"commodityCode": "CSV9.5C", "cards": [
            {"name": "Card 2", "image": "img/1/2.png",
             "details": {"cardName": "Card 2", "collectionNumber": "002/208", "rarityText": "C"}},
        ]}


class _AssertNoCallClient:
    """get_collection must never be invoked for out-of-scope targets."""
    def get_collection(self, commodity_code):
        raise AssertionError("get_collection must not be called for an out-of-scope target")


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

    def test_run_resets_dataset_cache_after_completion(self):
        db = self._db()
        orig_get_json = chs_client._get_json
        chs_client.reset_cache()
        calls = []
        def counting_fetch():
            calls.append(1)
            return {"dict": {}, "collections": [
                {"commodityCode": "CSV9.5C", "cards": [
                    {"name": "Card 2", "image": "img/1/2.png",
                     "details": {"cardName": "Card 2", "collectionNumber": "002/208", "rarityText": "C"}},
                ]},
            ]}
        chs_client._get_json = counting_fetch
        try:
            results = backfill_chs.run(db, set_id="CSV9.5C_zh-cn", dry_run=True, client=chs_client)
            # The client was actually used (the real fetch seam was hit once)...
            self.assertEqual(len(calls), 1)
            self.assertEqual(results[0]["planned"], 1)
            # ...but run() must reset the cache once the call completes, so the
            # long-lived API process doesn't pin a stale ~27MB dataset in memory forever.
            self.assertIsNone(chs_client._cached_dataset)
        finally:
            chs_client._get_json = orig_get_json
            chs_client.reset_cache()

    def test_all_empty_chs_excludes_non_c_scheme_set_even_with_zero_native(self):
        db = self._db()
        db.add(Set(id="SV10_zh-cn", tcg_set_id="SV10", name="international scheme", lang="zh-cn", total=50))
        db.commit()
        targets = backfill_chs._empty_chs_sets(db)
        self.assertNotIn("SV10", [t.tcg_set_id for t in targets])

    def test_all_empty_chs_includes_true_zero_native_c_scheme_set(self):
        db = self._db()
        targets = backfill_chs._empty_chs_sets(db)
        self.assertIn("CSV9.5C", [t.tcg_set_id for t in targets])

    def test_all_empty_chs_excludes_c_scheme_set_with_partial_native_coverage(self):
        db = self._db()
        db.add(Card(id="CSV9.5C-001_zh-cn", tcg_card_id="CSV9.5C-001", name="native",
                     set_id="CSV9.5C", number="001", lang="zh-cn"))
        db.commit()
        targets = backfill_chs._empty_chs_sets(db)
        self.assertNotIn("CSV9.5C", [t.tcg_set_id for t in targets])

    def test_run_set_id_out_of_scope_reports_skipped_reason_without_calling_client(self):
        db = self._db()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="japanese set", lang="ja", total=50))
        db.commit()
        results = backfill_chs.run(db, set_id="SV4a_ja", dry_run=True, client=_AssertNoCallClient())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["skipped_reason"], "not a zh-cn C-scheme set")
        self.assertEqual(results[0]["planned"], 0)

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
