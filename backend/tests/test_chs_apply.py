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
    def __init__(self, collection):
        self._collection = collection
    def get_collection(self, commodity_code):
        return self._collection


def _collection(numbers):
    cards = [
        {"name": f"Card {n}", "image": f"img/1/{n}.png",
         "details": {"cardName": f"Card {n}", "collectionNumber": f"{n:03d}/208", "rarityText": "C"}}
        for n in numbers
    ]
    return {"commodityCode": "CSV9.5C", "cards": cards}


@unittest.skipUnless(DEPS, "SQLAlchemy not installed in this lightweight test environment")
class ApplyBackfillTests(unittest.TestCase):
    def _setup(self, numbers=(2, 3)):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False)()
        db.add(Set(id="CSV9.5C_zh-cn", tcg_set_id="CSV9.5C", name="太晶盛聚", lang="zh-cn", total=208))
        db.commit()
        client = _FakeClient(_collection(numbers))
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
        row = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertEqual(row.data_source_provider, "ptcg-chs")

    def test_rerun_is_idempotent(self):
        db, client = self._setup()
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        result = bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped_existing"], 2)
        self.assertEqual(db.query(Card).count(), 2)

    def test_per_set_cap_raises(self):
        db, client = self._setup(numbers=tuple(range(2, 12)))
        with self.assertRaises(bf.chs_client.CHSDatasetError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, per_set_cap=5, client=client)

    def test_total_cap_midloop_leaves_no_dangling_rows(self):
        db, client = self._setup(numbers=(2, 3, 4))
        with self.assertRaises(bf.chs_client.CHSDatasetError):
            bf.apply_backfill(db, db.query(Set).first(), dry_run=False, total_cap=1, client=client)
        db.commit()
        self.assertEqual(db.query(Card).count(), 0)

    def test_native_row_reconciles_a_borrowed_row_on_later_upsert(self):
        db, client = self._setup(numbers=(2,))
        bf.apply_backfill(db, db.query(Set).first(), dry_run=False, client=client)
        borrowed = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertEqual(borrowed.data_source_provider, "ptcg-chs")
        # A later native TCGdex sync upserts the same id without a provider tag.
        from services.card_upsert import upsert_card
        upsert_card(db, {"id": "CSV9.5C-002_zh-cn", "tcg_card_id": "CSV9.5C-002",
                          "name": "native name", "set_id": "CSV9.5C", "number": "002", "lang": "zh-cn"})
        db.commit()
        reconciled = db.query(Card).filter(Card.id == "CSV9.5C-002_zh-cn").first()
        self.assertIsNone(reconciled.data_source_provider)
        self.assertEqual(reconciled.name, "native name")
