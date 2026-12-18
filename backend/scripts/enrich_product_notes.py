#!/usr/bin/env python3
"""Two-phase ProductGraphNode notes enricher for Daikin ENTRA.

Phase 1 (default): print Daikin ENTRA product count + samples.
Phase 2 (--enrich): create empty notes for all products, then fill Daikin ENTRA
from the brochure markdown.

Run on the DO droplet (after deploy/build):

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_notes.py

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_notes.py --enrich
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.knowledge_graph.neo4j_client import neo4j_client
from app.services.product_notes import (
    ProductNotesUnavailableError,
    count_daikin_entra_products,
    enrich_daikin_entra_notes,
    ensure_empty_notes_for_all_products,
)

DEFAULT_NOTES_FILE = BACKEND_ROOT / "data" / "notes" / "daikin_entra.md"


def _load_notes(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Notes file not found: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Notes file is empty: {path}")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Count Daikin ENTRA ProductGraphNode products, or --enrich to attach "
            "brochure notes (empty notes for all other products)."
        )
    )
    parser.add_argument(
        "--enrich",
        action="store_true",
        help="Create empty notes for all products and fill Daikin ENTRA from the MD file",
    )
    parser.add_argument(
        "--notes-file",
        type=Path,
        default=DEFAULT_NOTES_FILE,
        help=f"Markdown notes source (default: {DEFAULT_NOTES_FILE})",
    )
    parser.add_argument(
        "--sample-limit",
        type=int,
        default=10,
        help="How many sample titles to print in the count phase (default: 10)",
    )
    args = parser.parse_args()

    try:
        if not neo4j_client.connect():
            print("Could not connect to Neo4j. Check NEO4J_* env on the backend container.", file=sys.stderr)
            return 1

        print("=== Phase 1: Daikin ENTRA count ===")
        stats = count_daikin_entra_products(sample_limit=args.sample_limit)
        print(f"Daikin ENTRA products: {stats['daikin_entra_count']}")
        print(f"Already have non-empty notes: {stats['already_enriched']}")
        if stats["samples"]:
            print("Samples:")
            for row in stats["samples"]:
                title = row.get("title") or "(no title)"
                vendor = row.get("vendor") or "?"
                sid = row.get("shopify_id") or row.get("id")
                print(f"  - [{sid}] {vendor}: {title}")
        else:
            print("Samples: (none matched)")

        if not args.enrich:
            print("\nDry run only. Re-run with --enrich to write notes.")
            return 0

        print("\n=== Phase 2: enrich notes ===")
        notes_text = _load_notes(args.notes_file)
        print(f"Notes file: {args.notes_file} ({len(notes_text):,} chars)")

        empty_stats = ensure_empty_notes_for_all_products()
        print(
            f"All products: {empty_stats['product_count']:,} | "
            f"empty notes: {empty_stats['notes_empty']:,} | "
            f"filled notes: {empty_stats['notes_filled']:,}"
        )

        result = enrich_daikin_entra_notes(notes_text)
        print(f"Daikin ENTRA notes updated: {result['enriched']}")

        # Re-count filled ENTRA after write
        after = count_daikin_entra_products(sample_limit=3)
        print(
            f"Verify: {after['already_enriched']} / {after['daikin_entra_count']} "
            "Daikin ENTRA products now have notes"
        )
        return 0
    except (ProductNotesUnavailableError, FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        neo4j_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
