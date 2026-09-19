"""Fill zh-cn "C"-scheme sets TCGdex has no card data for at all, from
PTCG-CHS-Datasets (a Simplified Chinese card database mirror on GitHub).

Inserts card numbers as borrowed rows tagged data_source_provider='ptcg-chs'. Never
touches native rows or set metadata. Minimal field scope by design: name, number, rarity,
image, variant flags only — no price/attack/HP data, see
docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md for why.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from models import Card, Set
from services import chs_client
from services.card_upsert import upsert_card

logger = logging.getLogger(__name__)

PROVIDER = "ptcg-chs"
DEFAULT_PER_SET_CAP = 400
DEFAULT_TOTAL_CAP = 5000

# Source rarityText -> the app's existing (coarse) zh-cn rarity vocabulary.
_RARITY_MAP = {
    "C": "Common", "C★": "Common", "C★★": "Common",
    "U": "Uncommon", "U★": "Uncommon", "U★★": "Uncommon",
    "R": "Rare", "R★": "Rare", "R★★": "Rare",
    "RR": "Double rare",
    "SR": "Rare", "SAR": "Rare", "UR": "Rare", "ACE": "Rare",
}


def normalize_number(value) -> tuple[int, str] | None:
    """'162/190' -> (162, '162'); '7/190' -> (7, '007'); junk -> None."""
    if value is None:
        return None
    head = str(value).split("/", 1)[0].strip()
    if not head.isdigit():
        return None
    n = int(head)
    return n, f"{n:03d}"


def map_rarity(rarity_text) -> str:
    return _RARITY_MAP.get(str(rarity_text or ""), "None")


def variant_key_for_rarity_text(rarity_text) -> str:
    """Trailing star count on the tier string -> our 3-bucket variant key."""
    text = str(rarity_text or "")
    star_count = len(text) - len(text.rstrip("★"))
    if star_count >= 2:
        return "holo"
    if star_count == 1:
        return "reverse"
    return "normal"


def group_cards_by_number(cards: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for card in cards:
        parsed = normalize_number(card.get("details", {}).get("collectionNumber"))
        if parsed is not None:
            grouped[parsed[1]].append(card)
    return dict(grouped)
