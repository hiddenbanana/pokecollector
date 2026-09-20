"""Admin CLI: backfill missing Simplified Chinese cards from PTCG-CHS-Datasets.

Dry-run by default. Writing requires both --apply and --yes.

Source dataset is non-commercial/no-redistribution licensed -- deploy-branch only,
never PR upstream.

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


def _is_chs_scheme_set(tcg_set_id: str | None) -> bool:
    """True for zh-cn "C"-scheme commodity codes (CSV1C, CSV9.5C, CBB2C, CS1aC, ...),
    distinct from international-scheme zh-cn sets (e.g. SV10, SV9a) that TCGdex already
    natively covers. tcg_set_id never carries the _zh-cn language suffix in this codebase.
    """
    return bool(tcg_set_id) and tcg_set_id.endswith("C")


def _empty_chs_sets(db) -> list[Set]:
    native_counts = dict(
        db.query(Card.set_id, func.count(Card.id))
        .filter(Card.lang == "zh-cn", Card.data_source_provider.is_(None))
        .group_by(Card.set_id).all()
    )
    result = []
    for set_row in db.query(Set).filter(Set.lang == "zh-cn").all():
        if _is_chs_scheme_set(set_row.tcg_set_id) and native_counts.get(set_row.tcg_set_id, 0) == 0:
            result.append(set_row)
    return result


def run(db, *, set_id: str | None = None, all_empty_chs: bool = False,
        dry_run: bool = True, per_set_cap: int = chs_backfill.DEFAULT_PER_SET_CAP,
        total_cap: int = chs_backfill.DEFAULT_TOTAL_CAP, client=chs_client) -> list[dict]:
    try:
        if set_id:
            candidates = db.query(Set).filter(Set.id == set_id).all()
            targets = []
            results = []
            for t in candidates:
                if t.lang == "zh-cn" and _is_chs_scheme_set(t.tcg_set_id):
                    targets.append(t)
                else:
                    results.append({
                        "set": t.id, "planned": 0, "inserted": 0,
                        "skipped_existing": 0,
                        "skipped_reason": "not a zh-cn C-scheme set",
                        "dry_run": dry_run,
                    })
        elif all_empty_chs:
            targets = _empty_chs_sets(db)
            results = []
        else:
            targets = []
            results = []
        inserted_total = 0
        for set_row in targets:
            res = chs_backfill.apply_backfill(
                db, set_row, dry_run=dry_run, per_set_cap=per_set_cap,
                total_cap=total_cap, inserted_so_far=inserted_total, client=client)
            inserted_total += res["inserted"]
            results.append(res)
        return results
    finally:
        # The dataset cache is meant to live for one run() call, not the lifetime of
        # the long-lived FastAPI process (POST /sync/backfill-chinese runs this inline).
        # Only reset the real module's cache -- an injected test fake won't have it.
        if client is chs_client:
            chs_client.reset_cache()


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill missing Simplified Chinese cards from PTCG-CHS-Datasets")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", dest="set_id", help="single set DB id, e.g. CSV9.5C_zh-cn")
    group.add_argument("--all-empty-chs", action="store_true", help="all zh-cn C-scheme sets with zero native cards")
    parser.add_argument("--apply", action="store_true", help="write to the DB (default is dry-run)")
    parser.add_argument("--yes", action="store_true", help="required with --apply to confirm you have a DB backup")
    parser.add_argument("--dry-run", action="store_true", help="default; kept for symmetry with --apply")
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
