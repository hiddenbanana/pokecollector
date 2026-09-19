import unittest

try:
    from services import chs_client
    DEPS = True
except ModuleNotFoundError:
    DEPS = False


@unittest.skipUnless(DEPS, "backend modules not importable in this environment")
class CHSClientTests(unittest.TestCase):
    def setUp(self):
        self._orig = chs_client._get_json
        chs_client.reset_cache()

    def tearDown(self):
        chs_client._get_json = self._orig
        chs_client.reset_cache()

    def _stub(self, payload):
        chs_client._get_json = lambda: payload

    def test_get_collection_finds_matching_commodity_code(self):
        self._stub({"dict": {}, "collections": [
            {"commodityCode": "CSV9.5C", "name": "太晶盛聚", "cards": [{"name": "蛋蛋"}]},
            {"commodityCode": "CSV9C", "name": "other", "cards": []},
        ]})
        collection = chs_client.get_collection("CSV9.5C")
        self.assertEqual(collection["name"], "太晶盛聚")

    def test_get_collection_returns_none_when_not_found(self):
        self._stub({"dict": {}, "collections": []})
        self.assertIsNone(chs_client.get_collection("NOPE"))

    def test_dataset_is_fetched_once_and_cached(self):
        calls = []
        def counting_fetch():
            calls.append(1)
            return {"dict": {}, "collections": [{"commodityCode": "A", "cards": []}]}
        chs_client._get_json = counting_fetch
        chs_client.get_collection("A")
        chs_client.get_collection("A")
        chs_client.get_collection("MISSING")
        self.assertEqual(len(calls), 1)

    def test_reset_cache_forces_refetch(self):
        calls = []
        def counting_fetch():
            calls.append(1)
            return {"dict": {}, "collections": []}
        chs_client._get_json = counting_fetch
        chs_client.get_collection("A")
        chs_client.reset_cache()
        chs_client.get_collection("A")
        self.assertEqual(len(calls), 2)

    def test_missing_collections_list_raises(self):
        self._stub({"dict": {}})
        with self.assertRaises(chs_client.CHSDatasetError):
            chs_client.get_collection("A")

    def test_http_status_error_wrapped(self):
        import httpx
        def fake_get(url, timeout=None):
            return httpx.Response(status_code=500, request=httpx.Request("GET", url))
        orig_get = httpx.get
        httpx.get = fake_get
        try:
            with self.assertRaises(chs_client.CHSDatasetError):
                chs_client._get_json()
        finally:
            httpx.get = orig_get

    def test_image_base_url_is_the_raw_github_repo_root(self):
        self.assertEqual(
            chs_client.IMAGE_BASE_URL,
            "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main",
        )
