import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import chs_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, collections_by_code):
        self._collections = collections_by_code
    def get_collection(self, commodity_code):
        return self._collections.get(commodity_code)


def _collection(numbers):
    cards = [
        {"name": f"Card {n}", "image": f"img/1/{n}.png",
         "details": {"cardName": f"Card {n}", "collectionNumber": f"{n:03d}/208", "rarityText": "C"}}
        for n in numbers
    ]
    return {"commodityCode": "CSV9.5C", "cards": cards}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class PlanBackfillTests(unittest.TestCase):
    def _session_with_set(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="CSV9.5C_zh-cn", tcg_set_id="CSV9.5C", name="太晶盛聚", lang="zh-cn", total=208))
        # One native card already present: 001.
        db.add(Card(id="CSV9.5C-001_zh-cn", tcg_card_id="CSV9.5C-001", name="native",
                     set_id="CSV9.5C", number="001", lang="zh-cn"))
        db.commit()
        return db

    def test_plans_only_missing_numbers(self):
        db = self._session_with_set()
        client = _FakeClient({"CSV9.5C": _collection([1, 2])})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNone(plan.skipped_reason)
        numbers = [c["number"] for c in plan.cards]
        self.assertEqual(numbers, ["002"])  # 001 already native -> skipped

    def test_no_matching_collection_is_skipped(self):
        db = self._session_with_set()
        client = _FakeClient({})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])

    def test_fetch_failure_is_skipped_not_raised(self):
        db = self._session_with_set()
        class _Boom(_FakeClient):
            def get_collection(self, commodity_code):
                raise bf.chs_client.CHSDatasetError("boom")
        client = _Boom({})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])

    def test_null_cards_list_behaves_like_empty(self):
        db = self._session_with_set()
        client = _FakeClient({"CSV9.5C": {"commodityCode": "CSV9.5C", "cards": None}})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])
