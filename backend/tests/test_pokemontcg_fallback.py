import unittest

try:
    from services import pokemontcg_fallback
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class SearchCardsTests(unittest.TestCase):
    def setUp(self):
        self._orig = pokemontcg_fallback._search_cards

    def tearDown(self):
        pokemontcg_fallback._search_cards = self._orig

    def test_http_error_wrapped(self):
        import httpx

        def fake_get(url, params=None, timeout=None):
            return httpx.Response(status_code=500, request=httpx.Request("GET", url))

        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(pokemontcg_fallback.PokemonTCGError):
                pokemontcg_fallback._real_search_cards("Base Set", "4")
        finally:
            httpx.get = orig_get

    def test_missing_data_key_raises(self):
        import httpx

        def fake_get(url, params=None, timeout=None):
            return httpx.Response(status_code=200, json={}, request=httpx.Request("GET", url))

        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(pokemontcg_fallback.PokemonTCGError):
                pokemontcg_fallback._real_search_cards("Base Set", "4")
        finally:
            httpx.get = orig_get


if __name__ == "__main__":
    unittest.main()
