import unittest

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from models import Card, Set
    from services import tcgcsv_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _FakeClient:
    def __init__(self, groups, products, prices):
        self._groups, self._products, self._prices = groups, products, prices
    def list_japan_groups(self):
        return self._groups
    def get_group_products(self, group_id):
        return self._products
    def get_group_prices(self, group_id):
        return self._prices


def _products_for(numbers):
    out = []
    for n in numbers:
        out.append({"productId": n, "name": f"Card {n}",
                    "imageUrl": f"https://cdn/{n}.jpg",
                    "extendedData": [{"name": "Number", "value": f"{n}/190"}]})
    return out


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class PlanBackfillTests(unittest.TestCase):
    def _session_with_set(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="Shiny Treasure ex", lang="ja", total=360))
        # One native card already present: 147.
        db.add(Card(id="SV4a-147_ja", tcg_card_id="SV4a-147", name="native", set_id="SV4a", number="147", lang="ja"))
        db.commit()
        return db

    def test_plans_only_missing_numbers(self):
        db = self._session_with_set()
        prices = {147: {"subTypeName": "Normal", "marketPrice": 1}, 148: {"subTypeName": "Normal", "marketPrice": 2}}
        client = _FakeClient({"SV4A": 23601}, _products_for([147, 148]), prices)
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNone(plan.skipped_reason)
        numbers = [c["number"] for c in plan.cards]
        self.assertEqual(numbers, ["148"])  # 147 already native -> skipped

    def test_alignment_guard_skips_unmatched_set(self):
        db = self._session_with_set()
        client = _FakeClient({"SOMETHINGELSE": 1}, [], {})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])

    def test_fetch_failure_is_skipped_not_raised(self):
        db = self._session_with_set()
        class _Boom(_FakeClient):
            def get_group_products(self, group_id):
                raise bf.tcgcsv_client.TCGCSVError("boom")
        client = _Boom({"SV4A": 23601}, [], {})
        plan = bf.plan_backfill(db, db.query(Set).first(), client=client)
        self.assertIsNotNone(plan.skipped_reason)
        self.assertEqual(plan.cards, [])
