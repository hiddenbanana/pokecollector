import unittest

try:
    from services import tcgcsv_client
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class TCGCSVClientTests(unittest.TestCase):
    def setUp(self):
        self._orig = tcgcsv_client._get_json

    def tearDown(self):
        tcgcsv_client._get_json = self._orig

    def test_list_japan_groups_maps_abbrev_to_id(self):
        tcgcsv_client._get_json = lambda path: {"results": [
            {"groupId": 23601, "name": "SV4a: Shiny Treasure ex", "abbreviation": "SV4a"},
            {"groupId": 23600, "name": "SV3a: Raging Surf", "abbreviation": "sv3a"},
        ]}
        groups = tcgcsv_client.list_japan_groups()
        self.assertEqual(groups["SV4A"], 23601)
        self.assertEqual(groups["SV3A"], 23600)

    def test_get_group_products_returns_results(self):
        tcgcsv_client._get_json = lambda path: {"results": [{"productId": 1, "name": "Oddish - 001/190"}]}
        self.assertEqual(tcgcsv_client.get_group_products(23601)[0]["productId"], 1)

    def test_get_group_prices_keys_by_product_id(self):
        tcgcsv_client._get_json = lambda path: {"results": [
            {"productId": 567563, "subTypeName": "Normal", "marketPrice": 0.05},
            {"productId": 577393, "subTypeName": "Holofoil", "marketPrice": 0.63},
        ]}
        prices = tcgcsv_client.get_group_prices(23601)
        self.assertEqual(prices[567563]["marketPrice"], 0.05)
        self.assertEqual(prices[577393]["subTypeName"], "Holofoil")

    def test_missing_results_raises(self):
        tcgcsv_client._get_json = lambda path: {}
        with self.assertRaises(tcgcsv_client.TCGCSVError):
            tcgcsv_client.list_japan_groups()

    def test_http_status_error_wrapped(self):
        import httpx
        url = "https://tcgcsv.com/tcgplayer/85/groups"
        def fake_get(u, timeout=None, headers=None):
            return httpx.Response(status_code=500, request=httpx.Request("GET", url))
        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(tcgcsv_client.TCGCSVError):
                tcgcsv_client._get_json("85/groups")
        finally:
            httpx.get = orig_get

    def test_sends_browser_user_agent(self):
        # tcgcsv.com (Cloudflare) returns 401 to the default httpx User-Agent,
        # so _get_json MUST send a browser-like UA. Capture what is sent.
        import httpx
        captured = {}
        def fake_get(u, timeout=None, headers=None):
            captured["headers"] = headers or {}
            return httpx.Response(status_code=200, json={"results": []},
                                  request=httpx.Request("GET", u))
        orig_get = httpx.get
        httpx.get = fake_get
        try:
            tcgcsv_client._get_json("85/groups")
        finally:
            httpx.get = orig_get
        ua = captured["headers"].get("User-Agent", "")
        self.assertTrue(ua, "no User-Agent header sent")
        self.assertNotIn("python-httpx", ua.lower())
