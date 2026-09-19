import unittest

try:
    from services import chs_backfill as bf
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
    def _card001(self):
        set_row = _SetRow("CSV9.5C", "zh-cn")
        cards = [
            {"name": "蛋蛋", "image": "img/482/0.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C"}},
            {"name": "蛋蛋", "image": "img/482/1.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C★"}},
            {"name": "蛋蛋", "image": "img/482/2.png",
             "details": {"cardName": "蛋蛋", "collectionNumber": "001/208", "rarityText": "C★★"}},
        ]
        return bf.build_borrowed_card(set_row, "001", cards)

    def test_identity_and_tag(self):
        card = self._card001()
        self.assertEqual(card["id"], "CSV9.5C-001_zh-cn")
        self.assertEqual(card["tcg_card_id"], "CSV9.5C-001")
        self.assertEqual(card["set_id"], "CSV9.5C")
        self.assertEqual(card["number"], "001")
        self.assertEqual(card["lang"], "zh-cn")
        self.assertEqual(card["name"], "蛋蛋")
        self.assertEqual(card["data_source_provider"], "ptcg-chs")
        self.assertFalse(card["is_custom"])

    def test_rarity_and_variants(self):
        card = self._card001()
        self.assertEqual(card["rarity"], "Common")
        self.assertTrue(card["variants_normal"])
        self.assertTrue(card["variants_reverse"])
        self.assertTrue(card["variants_holo"])

    def test_image_uses_base_normal_row(self):
        card = self._card001()
        self.assertEqual(
            card["images_small"],
            "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/img/482/0.png",
        )
        self.assertEqual(card["images_small"], card["images_large"])

    def test_no_price_fields_set(self):
        card = self._card001()
        for key in card:
            self.assertFalse(key.startswith("price_"), f"unexpected price field {key}")

    def test_card_dict_only_uses_real_columns(self):
        card = self._card001()
        Card(**card)  # must not raise — the strongest guard against a typo'd key

    def test_falls_back_to_first_row_when_no_star_suffixed_tier_present(self):
        # SAR/RR/SR/UR/ACE tiers have no star suffix in the real dataset (confirmed during
        # design: only C/U/R ever appear with a star suffix), so a lone SAR row has 0
        # trailing stars and is treated as the "normal" tier by variant_key_for_rarity_text.
        set_row = _SetRow("CSV9.5C", "zh-cn")
        cards = [
            {"name": "稀有卡", "image": "img/482/9.png",
             "details": {"cardName": "稀有卡", "collectionNumber": "050/208", "rarityText": "SAR"}},
        ]
        card = bf.build_borrowed_card(set_row, "050", cards)
        self.assertEqual(card["name"], "稀有卡")
        self.assertEqual(card["rarity"], "Rare")
        self.assertTrue(card["variants_normal"])
        self.assertFalse(card["variants_holo"])
