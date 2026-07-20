import unittest

try:
    from models import Card
    from api.cards import _card_to_dict
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class SerializerTests(unittest.TestCase):
    def test_card_dict_exposes_provider(self):
        card = Card(id="SV4a-162_ja", tcg_card_id="SV4a-162", name="Letter of Encouragement",
                    set_id="SV4a", number="162", lang="ja", data_source_provider="tcgplayer")
        self.assertEqual(_card_to_dict(card)["data_source_provider"], "tcgplayer")
