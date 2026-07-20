"""Minimal client for TCGCSV (tcgcsv.com), a free no-auth mirror of TCGplayer.

Used as a failsafe source for Japanese cards missing from TCGdex. Only the
"Pokemon Japan" category (85) is read. All network access goes through the
single _get_json seam so tests can stub it.
"""

from __future__ import annotations

import httpx

JAPAN_CATEGORY_ID = 85
_BASE_URL = "https://tcgcsv.com/tcgplayer"
_TIMEOUT_SECONDS = 20
# tcgcsv.com is Cloudflare-fronted and returns 401 to the default httpx
# User-Agent (python-httpx/*). A browser-like UA is required to reach the JSON.
_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; pokecollector/1.0; +https://github.com/hiddenbanana/pokecollector)",
    "Accept": "application/json",
}


class TCGCSVError(Exception):
    """Raised when TCGCSV is unreachable or returns an unexpected shape."""


def _get_json(path: str) -> dict:
    url = f"{_BASE_URL}/{path}"
    try:
        resp = httpx.get(url, timeout=_TIMEOUT_SECONDS, headers=_DEFAULT_HEADERS)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TCGCSVError(f"TCGCSV request failed for {url}: {exc}") from exc


def _results(path: str) -> list[dict]:
    payload = _get_json(path)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise TCGCSVError(f"TCGCSV response for {path} had no results list")
    return results


def list_japan_groups() -> dict[str, int]:
    """Map upper-cased group abbreviation (e.g. 'SV4A') to its TCGplayer groupId."""
    groups: dict[str, int] = {}
    for group in _results(f"{JAPAN_CATEGORY_ID}/groups"):
        abbrev = str(group.get("abbreviation") or "").strip().upper()
        group_id = group.get("groupId")
        if abbrev and isinstance(group_id, int):
            groups[abbrev] = group_id
    return groups


def get_group_products(group_id: int) -> list[dict]:
    return _results(f"{JAPAN_CATEGORY_ID}/{group_id}/products")


def get_group_prices(group_id: int) -> dict[int, dict]:
    prices: dict[int, dict] = {}
    for row in _results(f"{JAPAN_CATEGORY_ID}/{group_id}/prices"):
        product_id = row.get("productId")
        if isinstance(product_id, int):
            prices[product_id] = row
    return prices
