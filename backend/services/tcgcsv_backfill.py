"""Fill TCGdex gaps in Japanese sets from TCGplayer (via TCGCSV).

Inserts ONLY card numbers missing from an already-synced JP set, as borrowed
rows tagged data_source_provider='tcgplayer'. Never touches native rows or set
metadata. See docs/superpowers/specs/2026-07-20-tcgcsv-backfill-failsafe-design.md.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from models import Card, Set
from services import tcgcsv_client
from services.card_upsert import upsert_card

logger = logging.getLogger(__name__)

PROVIDER = "tcgplayer"
DEFAULT_PER_SET_CAP = 400
DEFAULT_TOTAL_CAP = 5000

# Product-name parenthetical suffix -> our 3-bucket variant key.
_NAME_SUFFIX_VARIANTS = {
    "reverse holofoil": "reverse",
    "mirror holofoil": "reverse",
    "holofoil": "holo",
}
# TCGCSV price subTypeName -> variant key (fallback when the name has no suffix).
_SUBTYPE_VARIANTS = {
    "normal": "normal",
    "holofoil": "holo",
    "reverse holofoil": "reverse",
    "mirror holofoil": "reverse",
}
_NAME_SUFFIX_RE = re.compile(r"\(([^)]+)\)\s*$")


def normalize_number(value) -> tuple[int, str] | None:
    """'162/190' -> (162, '162'); '7/190' -> (7, '007'); junk -> None."""
    if value is None:
        return None
    head = str(value).split("/", 1)[0].strip()
    if not head.isdigit():
        return None
    n = int(head)
    return n, f"{n:03d}"


def product_number(product: dict) -> str | None:
    for entry in product.get("extendedData", []) or []:
        if str(entry.get("name", "")).strip().lower() == "number":
            parsed = normalize_number(entry.get("value"))
            return parsed[1] if parsed else None
    return None


def variant_key_for_product(product: dict, price_row: dict | None) -> str | None:
    match = _NAME_SUFFIX_RE.search(str(product.get("name", "")))
    if match:
        key = _NAME_SUFFIX_VARIANTS.get(match.group(1).strip().lower())
        if key:
            return key
    subtype = str((price_row or {}).get("subTypeName", "")).strip().lower()
    return _SUBTYPE_VARIANTS.get(subtype)


def group_products_by_number(products: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for product in products:
        number = product_number(product)
        if number is not None:
            grouped[number].append(product)
    return dict(grouped)


from models import Card as _Card

_CARD_COLUMNS = {c.name for c in _Card.__table__.columns}


def _set_if_column(card: dict, column: str, value) -> None:
    if column in _CARD_COLUMNS:
        card[column] = value


def _strip_variant_suffix(name: str) -> str:
    return _NAME_SUFFIX_RE.sub("", str(name or "")).strip()


def build_borrowed_card(set_row, number3: str, products: list[dict], prices: dict[int, dict]) -> dict:
    """Fold one card number's variant products into a single upsert-ready dict."""
    tcg_set_id = set_row.tcg_set_id
    lang = set_row.lang or "en"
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

    normal_product = None
    for product in products:
        price_row = prices.get(product.get("productId"))
        key = variant_key_for_product(product, price_row)
        if key is None:
            continue
        card[f"variants_{key}"] = True
        low = price_row.get("lowPrice") if price_row else None
        mid = price_row.get("midPrice") if price_row else None
        high = price_row.get("highPrice") if price_row else None
        market = price_row.get("marketPrice") if price_row else None
        _set_if_column(card, f"price_tcg_{key}_low", low)
        _set_if_column(card, f"price_tcg_{key}_mid", mid)
        _set_if_column(card, f"price_tcg_{key}_high", high)
        _set_if_column(card, f"price_tcg_{key}_market", market)
        if key == "normal":
            normal_product = product
            card["price_market"] = market
            card["price_low"] = low

    # Name + image: prefer the normal/base product, else the first product.
    base = normal_product or (products[0] if products else {})
    card["name"] = _strip_variant_suffix(base.get("name", "")) or tcg_card_id
    image = base.get("imageUrl")
    card["images_small"] = image
    card["images_large"] = image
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


def plan_backfill(db: Session, set_row: Set, *, client=tcgcsv_client) -> BackfillPlan:
    plan = BackfillPlan(set_db_id=set_row.id, tcg_set_id=set_row.tcg_set_id)
    lang = set_row.lang or "en"
    abbrev = str(set_row.tcg_set_id or "").strip().upper()
    try:
        groups = client.list_japan_groups()
    except tcgcsv_client.TCGCSVError as exc:
        plan.skipped_reason = f"TCGCSV groups unavailable: {exc}"
        return plan

    group_id = groups.get(abbrev)
    if group_id is None:
        plan.skipped_reason = f"no TCGplayer Japan group aligned to set id {set_row.tcg_set_id!r}"
        return plan

    try:
        products = client.get_group_products(group_id)
        prices = client.get_group_prices(group_id)
    except tcgcsv_client.TCGCSVError as exc:
        plan.skipped_reason = f"TCGCSV products/prices unavailable for {abbrev}: {exc}"
        return plan

    native = _native_numbers(db, set_row.tcg_set_id, lang)
    grouped = group_products_by_number(products)
    for number3 in sorted(grouped, key=lambda s: int(s)):
        if number3 in native:
            continue
        plan.cards.append(build_borrowed_card(set_row, number3, grouped[number3], prices))
    return plan


def apply_backfill(db: Session, set_row: Set, *, dry_run: bool = True,
                   per_set_cap: int = DEFAULT_PER_SET_CAP, total_cap: int = DEFAULT_TOTAL_CAP,
                   inserted_so_far: int = 0, client=tcgcsv_client) -> dict:
    plan = plan_backfill(db, set_row, client=client)
    result = {
        "set": set_row.id, "planned": len(plan.cards), "inserted": 0,
        "skipped_existing": 0, "skipped_reason": plan.skipped_reason, "dry_run": dry_run,
    }
    if plan.skipped_reason or not plan.cards:
        return result

    if len(plan.cards) > per_set_cap:
        raise tcgcsv_client.TCGCSVError(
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
            raise tcgcsv_client.TCGCSVError(
                f"total insert cap {total_cap} reached while backfilling {set_row.id}; aborting")
        if not dry_run:
            upsert_card(db, card)
            result["inserted"] += 1

    if not dry_run and result["inserted"]:
        db.commit()
    return result
