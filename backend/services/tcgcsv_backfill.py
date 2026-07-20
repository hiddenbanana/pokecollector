"""Fill TCGdex gaps in Japanese sets from TCGplayer (via TCGCSV).

Inserts ONLY card numbers missing from an already-synced JP set, as borrowed
rows tagged data_source_provider='tcgplayer'. Never touches native rows or set
metadata. See docs/superpowers/specs/2026-07-20-tcgcsv-backfill-failsafe-design.md.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict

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
