"""Live, per-request image fallback via pokemontcg.io.

Only ever consulted when a card (English-language only — pokemontcg.io has
no meaningful non-English coverage) has no image from any other source. A
confirmed hit or confirmed miss is permanent (Card.pokemontcg_checked_at);
transient failures are not remembered and retry on the next view. All
network access goes through _real_search_cards so tests can stub it.
"""

from __future__ import annotations

import datetime

import httpx
from sqlalchemy.orm import Session

from models import Card, Set
from services.card_numbers import card_number_matches

_BASE_URL = "https://api.pokemontcg.io/v2"
_TIMEOUT_SECONDS = 10


class PokemonTCGError(Exception):
    """Raised when pokemontcg.io is unreachable or returns an unexpected shape."""


def _real_search_cards(set_name: str, number: str) -> list[dict]:
    query = f'set.name:"{set_name}" number:"{number}"'
    try:
        resp = httpx.get(f"{_BASE_URL}/cards", params={"q": query}, timeout=_TIMEOUT_SECONDS)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PokemonTCGError(f"pokemontcg.io request failed: {exc}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise PokemonTCGError("pokemontcg.io response had no data list")
    return data


# Tests monkeypatch this name directly (same pattern as tcgcsv_client._get_json).
_search_cards = _real_search_cards


def _find_match(results: list[dict], name: str, number: str) -> dict | None:
    target_name = (name or "").strip().casefold()
    if not target_name:
        return None
    for entry in results:
        entry_name = str(entry.get("name") or "").strip().casefold()
        if entry_name != target_name:
            continue
        if card_number_matches(entry.get("number"), number):
            return entry
    return None
