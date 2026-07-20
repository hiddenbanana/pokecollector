import unittest

try:
    from services import tcgcsv_backfill as bf
    from models import Card
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


class _SetRow:
    def __init__(self, tcg_set_id, lang, is_digital=False):
        self.tcg_set_id = tcg_set_id
        self.lang = lang
        self.is_digital = is_digital


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BuildBorrowedCardTests(unittest.TestCase):
    def _card162(self):
        set_row = _SetRow("SV4a", "ja")
        products = [
            {"productId": 567563, "name": "Letter of Encouragement",
             "imageUrl": "https://tcgplayer-cdn.tcgplayer.com/product/567563_200w.jpg",
             "extendedData": [{"name": "Number", "value": "162/190"}]},
            {"productId": 577393, "name": "Letter of Encouragement (Mirror Holofoil)",
             "imageUrl": "https://tcgplayer-cdn.tcgplayer.com/product/577393_200w.jpg",
             "extendedData": [{"name": "Number", "value": "162/190"}]},
        ]
        prices = {
            567563: {"productId": 567563, "subTypeName": "Normal", "lowPrice": 0.01, "midPrice": 0.03,
                     "highPrice": 0.5, "marketPrice": 0.05},
            577393: {"productId": 577393, "subTypeName": "Holofoil", "lowPrice": 0.39, "midPrice": 0.6,
                     "highPrice": 2.0, "marketPrice": 0.63},
        }
        return bf.build_borrowed_card(set_row, "162", products, prices)

    def test_identity_and_tag(self):
        card = self._card162()
        self.assertEqual(card["id"], "SV4a-162_ja")
        self.assertEqual(card["tcg_card_id"], "SV4a-162")
        self.assertEqual(card["set_id"], "SV4a")
        self.assertEqual(card["number"], "162")
        self.assertEqual(card["lang"], "ja")
        self.assertEqual(card["name"], "Letter of Encouragement")  # base name, suffix stripped
        self.assertEqual(card["data_source_provider"], "tcgplayer")
        self.assertFalse(card["is_custom"])

    def test_variants_and_prices(self):
        card = self._card162()
        self.assertTrue(card["variants_normal"])
        self.assertTrue(card["variants_reverse"])
        self.assertEqual(card["price_tcg_normal_market"], 0.05)
        self.assertEqual(card["price_tcg_reverse_market"], 0.63)
        # top-level generic price mirrors the normal variant
        self.assertEqual(card["price_market"], 0.05)
        self.assertEqual(card["price_low"], 0.01)
        # image comes from the base (normal) product
        self.assertEqual(card["images_small"], "https://tcgplayer-cdn.tcgplayer.com/product/567563_200w.jpg")

    def test_card_dict_only_uses_real_columns(self):
        card = self._card162()
        # reverse/holo have no _high column; the guard must drop it.
        self.assertNotIn("price_tcg_reverse_high", card)
        # The strongest guard: the dict must be constructable as a real Card
        # (upsert_card does Card(**card_data)); an unknown column key would raise TypeError here.
        Card(**card)  # must not raise

    def test_strip_variant_suffix(self):
        self.assertEqual(bf._strip_variant_suffix("Munkidori (Mirror Holofoil)"), "Munkidori")
        self.assertEqual(bf._strip_variant_suffix("Letter of Encouragement"), "Letter of Encouragement")
