"""Admin CLI: backfill missing Simplified Chinese cards from PTCG-CHS-Datasets.

Dry-run by default. Writing requires both --apply and --yes.

Example:
  python -m scripts.backfill_chs --set CSV9.5C_zh-cn --dry-run
  python -m scripts.backfill_chs --all-empty-chs --apply --yes
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import func

from database import SessionLocal
from models import Card, Set
from services import chs_backfill, chs_client


def _empty_chs_sets(db) -> list[Set]:
    native_counts = dict(
        db.query(Card.set_id, func.count(Card.id))
        .filter(Card.lang == "zh-cn", Card.data_source_provider.is_(None))
        .group_by(Card.set_id).all()
    )
    result = []
    for set_row in db.query(Set).filter(Set.lang == "zh-cn").all():
        if set_row.total and native_counts.get(set_row.tcg_set_id, 0) < set_row.total:
            result.append(set_row)
    return result


def run(db, *, set_id: str | None = None, all_empty_chs: bool = False,
        dry_run: bool = True, per_set_cap: int = chs_backfill.DEFAULT_PER_SET_CAP,
        total_cap: int = chs_backfill.DEFAULT_TOTAL_CAP, client=chs_client) -> list[dict]:
    if set_id:
        targets = db.query(Set).filter(Set.id == set_id).all()
    elif all_empty_chs:
        targets = _empty_chs_sets(db)
    else:
        targets = []
    results, inserted_total = [], 0
    for set_row in targets:
        res = chs_backfill.apply_backfill(
            db, set_row, dry_run=dry_run, per_set_cap=per_set_cap,
            total_cap=total_cap, inserted_so_far=inserted_total, client=client)
        inserted_total += res["inserted"]
        results.append(res)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill missing Simplified Chinese cards from PTCG-CHS-Datasets")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", dest="set_id", help="single set DB id, e.g. CSV9.5C_zh-cn")
    group.add_argument("--all-empty-chs", action="store_true", help="all zh-cn sets with fewer native cards than Set.total")
    parser.add_argument("--apply", action="store_true", help="write to the DB (default is dry-run)")
    parser.add_argument("--yes", action="store_true", help="required with --apply to confirm you have a DB backup")
    parser.add_argument("--per-set-cap", type=int, default=chs_backfill.DEFAULT_PER_SET_CAP)
    parser.add_argument("--total-cap", type=int, default=chs_backfill.DEFAULT_TOTAL_CAP)
    args = parser.parse_args()

    if args.apply and not args.yes:
        print("WARNING: --apply writes to the LIVE database. Back it up first, e.g.:\n"
              "  docker exec pokemon-backend sh -c 'PW=$(printf \"%s\" \"$DATABASE_URL\" | "
              "sed -E \"s|.*://[^:]+:([^@]+)@.*|\\1|\"); PGPASSWORD=\"$PW\" pg_dump -h postgres "
              "-U pokemon -d pokemon_tcg -Fc -f /app/backups/pre-chs.dump'\n"
              "Re-run with --apply --yes once backed up.", file=sys.stderr)
        return 2

    db = SessionLocal()
    try:
        results = run(db, set_id=args.set_id, all_empty_chs=args.all_empty_chs,
                      dry_run=not args.apply, per_set_cap=args.per_set_cap, total_cap=args.total_cap)
        print(json.dumps(results, indent=2))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
