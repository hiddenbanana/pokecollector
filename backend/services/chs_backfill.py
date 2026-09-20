"""Fill zh-cn "C"-scheme sets TCGdex has no card data for at all, from
PTCG-CHS-Datasets (a Simplified Chinese card database mirror on GitHub).

Inserts card numbers as borrowed rows tagged data_source_provider='ptcg-chs'. Never
touches native rows or set metadata. Minimal field scope by design: name, number, rarity,
image, variant flags only — no price/attack/HP data, see
docs/superpowers/specs/2026-09-19-chs-backfill-failsafe-design.md for why.

Source dataset is non-commercial/no-redistribution licensed — deploy-branch only, never
PR upstream.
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
        if not isinstance(card, dict):
            continue
        parsed = normalize_number((card.get("details") or {}).get("collectionNumber"))
        if parsed is not None:
            grouped[parsed[1]].append(card)
    return dict(grouped)


def build_borrowed_card(set_row, number3: str, cards: list[dict]) -> dict:
    """Fold one card number's rarity-tier rows into a single upsert-ready dict."""
    tcg_set_id = set_row.tcg_set_id
    lang = set_row.lang or "zh-cn"
    tcg_card_id = f"{tcg_set_id}-{number3}"
    card: dict = {
        "id": f"{tcg_card_id}_{lang}",
        "tcg_card_id": tcg_card_id,
        "set_id": tcg_set_id,
        "number": number3,
        "lang": lang,
        "is_custom": False,
        "is_digital": bool(getattr(set_row, "is_digital", False)),
        "data_source_provider": PROVIDER,
        "variants_normal": False,
        "variants_reverse": False,
        "variants_holo": False,
    }

    base_row = None
    for row in cards:
        details = row.get("details", {}) or {}
        key = variant_key_for_rarity_text(details.get("rarityText"))
        card[f"variants_{key}"] = True
        if key == "normal":
            base_row = row

    base_row = base_row or (cards[0] if cards else {})
    details = base_row.get("details", {}) or {}
    card["name"] = details.get("cardName") or base_row.get("name") or tcg_card_id
    card["rarity"] = map_rarity(details.get("rarityText"))

    image_path = base_row.get("image")
    if image_path:
        image_url = f"{chs_client.IMAGE_BASE_URL}/{image_path}"
        card["images_small"] = image_url
        card["images_large"] = image_url

    return card


@dataclass
class BackfillPlan:
    set_db_id: str
    tcg_set_id: str
    cards: list[dict] = field(default_factory=list)
    skipped_reason: str | None = None


def _native_numbers(db: Session, tcg_set_id: str, lang: str) -> set[str]:
    rows = db.query(Card.number).filter(
        Card.set_id == tcg_set_id,
        Card.lang == lang,
        Card.data_source_provider.is_(None),
    ).all()
    return {str(r[0]) for r in rows if r[0] is not None}


def plan_backfill(db: Session, set_row: Set, *, client=chs_client) -> BackfillPlan:
    plan = BackfillPlan(set_db_id=set_row.id, tcg_set_id=set_row.tcg_set_id)
    lang = set_row.lang or "zh-cn"
    try:
        collection = client.get_collection(set_row.tcg_set_id)
    except chs_client.CHSDatasetError as exc:
        plan.skipped_reason = f"CHS dataset unavailable: {exc}"
        return plan

    if collection is None:
        plan.skipped_reason = f"no CHS collection found for commodityCode {set_row.tcg_set_id!r}"
        return plan

    native = _native_numbers(db, set_row.tcg_set_id, lang)
    grouped = group_cards_by_number(collection.get("cards") or [])
    for number3 in sorted(grouped, key=lambda s: int(s)):
        if number3 in native:
            continue
        plan.cards.append(build_borrowed_card(set_row, number3, grouped[number3]))
    return plan


def apply_backfill(db: Session, set_row: Set, *, dry_run: bool = True,
                   per_set_cap: int = DEFAULT_PER_SET_CAP, total_cap: int = DEFAULT_TOTAL_CAP,
                   inserted_so_far: int = 0, client=chs_client) -> dict:
    plan = plan_backfill(db, set_row, client=client)
    result = {
        "set": set_row.id, "planned": len(plan.cards), "inserted": 0,
        "skipped_existing": 0, "skipped_reason": plan.skipped_reason, "dry_run": dry_run,
    }
    if plan.skipped_reason or not plan.cards:
        return result

    if len(plan.cards) > per_set_cap:
        raise chs_client.CHSDatasetError(
            f"{set_row.id}: {len(plan.cards)} planned exceeds per-set cap {per_set_cap}; aborting")

    existing_ids = {
        r[0] for r in db.query(Card.id).filter(
            Card.id.in_([c["id"] for c in plan.cards])).all()
    }
    to_insert_count = 0
    for card in plan.cards:
        if card["id"] in existing_ids:
            result["skipped_existing"] += 1
            continue
        to_insert_count += 1
        if inserted_so_far + to_insert_count > total_cap:
            db.rollback()
            raise chs_client.CHSDatasetError(
                f"total insert cap {total_cap} reached while backfilling {set_row.id}; aborting")
        if not dry_run:
            upsert_card(db, card)
            result["inserted"] += 1

    if not dry_run and result["inserted"]:
        db.commit()
    return result
