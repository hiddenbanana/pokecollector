import unittest

try:
    from services import chs_backfill as bf
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class BackfillHelperTests(unittest.TestCase):
    def test_normalize_number_pads_to_three(self):
        self.assertEqual(bf.normalize_number("001/208"), (1, "001"))
        self.assertEqual(bf.normalize_number("162/190"), (162, "162"))
        self.assertEqual(bf.normalize_number("360"), (360, "360"))

    def test_normalize_number_rejects_junk(self):
        self.assertIsNone(bf.normalize_number(""))
        self.assertIsNone(bf.normalize_number("N/A"))
        self.assertIsNone(bf.normalize_number(None))

    def test_map_rarity_common_uncommon_rare_tiers(self):
        for text in ("C", "C★", "C★★"):
            self.assertEqual(bf.map_rarity(text), "Common")
        for text in ("U", "U★", "U★★"):
            self.assertEqual(bf.map_rarity(text), "Uncommon")
        for text in ("R", "R★", "R★★"):
            self.assertEqual(bf.map_rarity(text), "Rare")

    def test_map_rarity_double_rare(self):
        self.assertEqual(bf.map_rarity("RR"), "Double rare")

    def test_map_rarity_high_tiers_fall_back_to_rare(self):
        for text in ("SR", "SAR", "UR", "ACE"):
            self.assertEqual(bf.map_rarity(text), "Rare")

    def test_map_rarity_unknown_falls_back_to_none(self):
        self.assertEqual(bf.map_rarity("SOMETHING NEW"), "None")
        self.assertEqual(bf.map_rarity(None), "None")

    def test_variant_key_for_rarity_text_counts_trailing_stars(self):
        self.assertEqual(bf.variant_key_for_rarity_text("C"), "normal")
        self.assertEqual(bf.variant_key_for_rarity_text("C★"), "reverse")
        self.assertEqual(bf.variant_key_for_rarity_text("C★★"), "holo")
        self.assertEqual(bf.variant_key_for_rarity_text("RR"), "normal")
        self.assertEqual(bf.variant_key_for_rarity_text(None), "normal")

    def test_group_cards_by_number(self):
        cards = [
            {"details": {"collectionNumber": "001/208", "rarityText": "C"}},
            {"details": {"collectionNumber": "001/208", "rarityText": "C★"}},
            {"details": {"collectionNumber": "002/208", "rarityText": "U"}},
            {"details": {"collectionNumber": "", "rarityText": "C"}},  # unparsable -> ignored
        ]
        grouped = bf.group_cards_by_number(cards)
        self.assertEqual(len(grouped["001"]), 2)
        self.assertEqual(len(grouped["002"]), 1)
        self.assertNotIn("", grouped)

    def test_group_cards_by_number_ignores_null_details(self):
        cards = [
            {"details": None, "name": "malformed"},
            {"details": {"collectionNumber": "001/208", "rarityText": "C"}},
        ]
        grouped = bf.group_cards_by_number(cards)
        self.assertEqual(len(grouped["001"]), 1)
        self.assertEqual(sum(len(v) for v in grouped.values()), 1)

    def test_group_cards_by_number_ignores_non_dict_entries(self):
        cards = [
            "not a dict",
            {"details": {"collectionNumber": "001/208", "rarityText": "C"}},
        ]
        grouped = bf.group_cards_by_number(cards)
        self.assertEqual(len(grouped["001"]), 1)
