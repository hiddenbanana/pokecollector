"""Minimal client for the PTCG-CHS-Datasets GitHub JSON, a free no-auth mirror of the
official Simplified Chinese Pokemon TCG card database.

Used as a failsafe source for zh-cn "C"-scheme sets TCGdex has no card data for at all
(e.g. CSV9.5C). See docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md.

The dataset's own README restricts use to non-commercial, academic, or research purposes
with no redistribution — this stays deploy-branch-only and is never PR'd upstream.

All network access goes through the single _get_json seam so tests can stub it. The
dataset is ~27MB covering every set; fetched and cached once per process. reset_cache()
drops the cache (used by tests, and safe to call between runs for a fresher copy).
"""

from __future__ import annotations

import httpx

_DATASET_URL = "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main/ptcg_chs_infos.json"
IMAGE_BASE_URL = "https://raw.githubusercontent.com/duanxr/PTCG-CHS-Datasets/main"
_TIMEOUT_SECONDS = 60  # ~27MB download

_cached_dataset: dict | None = None


class CHSDatasetError(Exception):
    """Raised when the CHS dataset is unreachable or has an unexpected shape."""


def _get_json() -> dict:
    try:
        resp = httpx.get(_DATASET_URL, timeout=_TIMEOUT_SECONDS)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CHSDatasetError(f"CHS dataset request failed: {exc}") from exc


def reset_cache() -> None:
    global _cached_dataset
    _cached_dataset = None


def _dataset() -> dict:
    global _cached_dataset
    if _cached_dataset is None:
        payload = _get_json()
        collections = payload.get("collections") if isinstance(payload, dict) else None
        if not isinstance(collections, list):
            raise CHSDatasetError("CHS dataset response had no collections list")
        _cached_dataset = payload
    return _cached_dataset


def get_collection(commodity_code: str) -> dict | None:
    """Return the collection dict whose commodityCode matches, or None."""
    for collection in _dataset().get("collections", []):
        if collection.get("commodityCode") == commodity_code:
            return collection
    return None
