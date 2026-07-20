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
        self._g, self._p, self._pr = groups, products, prices
    def list_japan_groups(self): return self._g
    def get_group_products(self, gid): return self._p
    def get_group_prices(self, gid): return self._pr


def _products_for(numbers):
    return [{"productId": n, "name": f"Card {n}", "imageUrl": f"https://cdn/{n}.jpg",
             "extendedData": [{"name": "Number", "value": f"{n}/190"}]} for n in numbers]


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class ApplyBackfillTests(unittest.TestCase):
    def _setup(self, numbers=(148, 149)):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="SV4a_ja", tcg_set_id="SV4a", name="Shiny Treasure ex", lang="ja", total=360))
        db.commit()
        prices = {n: {"subTypeName": "Normal", "marketPrice": 1.0, "lowPrice": 0.5} for n in numbers}
        client = _FakeClient({"SV4A": 23601}, _products_for(numbers), prices)
        return db, client

    def test_dry_run_writes_nothing(self):
        db, client = self._setup()
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=True, client=client)
        self.assertEqual(result["planned"], 2)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(db.query(Card).count(), 0)

    def test_apply_inserts_missing(self):
        db, client = self._setup()
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 2)
        self.assertTrue(db.query(Card).filter(Card.id == "SV4a-148_ja").first().data_source_provider == "tcgplayer")

    def test_rerun_is_idempotent(self):
        db, client = self._setup()
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped_existing"], 2)
        self.assertEqual(db.query(Card).count(), 2)

    def test_per_set_cap_raises(self):
        db, client = self._setup(numbers=tuple(range(148, 158)))
        with self.assertRaises(bf.tcgcsv_client.TCGCSVError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, per_set_cap=5, client=client)

    def test_total_cap_midloop_leaves_no_dangling_rows(self):
        db, client = self._setup(numbers=(148, 149, 150))
        with self.assertRaises(bf.tcgcsv_client.TCGCSVError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, total_cap=1, client=client)
        # Nothing from the aborted call may survive a later unrelated commit.
        db.commit()
        self.assertEqual(db.query(Card).count(), 0)
