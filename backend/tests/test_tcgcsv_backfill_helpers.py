import unittest

try:
    from services import tcgcsv_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BackfillHelperTests(unittest.TestCase):
    def test_normalize_number_pads_to_three(self):
        self.assertEqual(bf.normalize_number("162/190"), (162, "162"))
        self.assertEqual(bf.normalize_number("7/190"), (7, "007"))
        self.assertEqual(bf.normalize_number("360"), (360, "360"))

    def test_normalize_number_rejects_junk(self):
        self.assertIsNone(bf.normalize_number(""))
        self.assertIsNone(bf.normalize_number("SWSH-Promo"))
        self.assertIsNone(bf.normalize_number(None))

    def test_product_number_from_extended_data(self):
        product = {"extendedData": [{"name": "Number", "value": "162/190"}]}
        self.assertEqual(bf.product_number(product), "162")

    def test_variant_key_from_name_suffix(self):
        self.assertEqual(bf.variant_key_for_product({"name": "Letter of Encouragement (Mirror Holofoil)"}, None), "reverse")
        self.assertEqual(bf.variant_key_for_product({"name": "X (Reverse Holofoil)"}, None), "reverse")
        self.assertEqual(bf.variant_key_for_product({"name": "X (Holofoil)"}, None), "holo")

    def test_variant_key_falls_back_to_subtype(self):
        self.assertEqual(bf.variant_key_for_product({"name": "Oddish - 001/190"}, {"subTypeName": "Normal"}), "normal")
        self.assertEqual(bf.variant_key_for_product({"name": "Pikachu"}, {"subTypeName": "Holofoil"}), "holo")
        self.assertIsNone(bf.variant_key_for_product({"name": "Sealed Box"}, {"subTypeName": "Unopened"}))

    def test_group_products_by_number(self):
        products = [
            {"name": "Letter of Encouragement", "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"name": "Letter of Encouragement (Mirror Holofoil)", "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"name": "Sealed Box"},  # no number -> ignored
        ]
        grouped = bf.group_products_by_number(products)
        self.assertEqual(len(grouped["162"]), 2)
        self.assertNotIn(None, grouped)
