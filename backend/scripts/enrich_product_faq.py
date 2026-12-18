#!/usr/bin/env python3
"""Generate ProductGraphNode FAQ nodes via Claude for Shopify products.

Phase 1 (default): print FAQ coverage counts + sample products still missing FAQs.
Phase 2 (--enrich): create empty FAQ nodes for all products, then call Claude to
generate 5–6 Q&A pairs per product from title/description/specs/notes.

Run on the DO droplet (after deploy/build):

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_faq.py

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_faq.py --enrich --limit 25

  # Single product / limited batch / regenerate
  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_faq.py --enrich --product-id 9785832472867

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/enrich_product_faq.py --enrich --force

  # Retry failed SKUs (resolves SKU → product id, one at a time, prints report)
  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/retry_product_faq.py --file /tmp/failed_skus.txt
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.config import settings
from app.knowledge_graph.neo4j_client import neo4j_client
from app.services.product_faq import (
    ProductFaqUnavailableError,
    count_faq_status,
    enrich_product_faqs,
    enrich_product_faqs_batch,
)


def _progress(message: str) -> None:
    """Print one progress line and flush so docker exec shows it immediately."""
    print(message, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Count ProductGraphNode FAQ coverage, or --enrich to generate FAQs "
            "with Claude from each product's fields."
        )
    )
    parser.add_argument(
        "--enrich",
        action="store_true",
        help="Generate and store FAQs for products that do not already have them",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate FAQs even when content already exists",
    )
    parser.add_argument(
        "--product-id",
        type=str,
        default=None,
        help="Enrich only this Shopify product id (e.g. 9785832472867)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max number of products to enrich in this run",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds to sleep between Claude calls when --concurrency is 1 (default: 0.5)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Parallel Claude calls (default: FAQ_ENRICH_CONCURRENCY env / settings, usually 5)",
    )
    parser.add_argument(
        "--batch",
        action="store_true",
        help="Use the Message Batches API (50%% cheaper, async; recommended for thousands of products)",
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
            print(
                "Could not connect to Neo4j. Check NEO4J_* env on the backend container.",
                file=sys.stderr,
            )
            return 1

        print("=== Phase 1: FAQ coverage ===", flush=True)
        stats = count_faq_status(sample_limit=args.sample_limit)
        print(f"Products: {stats['product_count']:,}", flush=True)
        print(f"With FAQ: {stats['with_faq']:,}", flush=True)
        print(f"Without FAQ: {stats['without_faq']:,}", flush=True)
        if stats["samples_needing_faq"]:
            print("Samples needing FAQ:", flush=True)
            for row in stats["samples_needing_faq"]:
                title = row.get("title") or "(no title)"
                vendor = row.get("vendor") or "?"
                sid = row.get("shopify_id") or row.get("id")
                print(f"  - [{sid}] {vendor}: {title}", flush=True)
        else:
            print("Samples needing FAQ: (none)", flush=True)

        if not args.enrich:
            print("\nDry run only. Re-run with --enrich to generate FAQs via Claude.")
            return 0

        if not settings.anthropic_api_key.strip():
            print(
                "ERROR: ANTHROPIC_API_KEY is not configured on this process.",
                file=sys.stderr,
            )
            return 1

        print("\n=== Phase 2: enrich FAQs via Claude ===", flush=True)
        print(f"Model: {settings.anthropic_model}", flush=True)
        workers = max(1, args.concurrency if args.concurrency is not None else settings.faq_enrich_concurrency)
        print(f"Concurrency: {workers}", flush=True)
        if args.product_id:
            print(f"Scope: product-id={args.product_id}", flush=True)
        if args.limit is not None:
            print(f"Limit: {args.limit}", flush=True)
        else:
            print(
                "Warning: no --limit set; this will call Claude for every product without FAQ.",
                flush=True,
            )
        if args.force:
            print("Force: regenerating existing FAQs", flush=True)

        if args.batch:
            result = enrich_product_faqs_batch(
                force=args.force,
                product_id=args.product_id,
                limit=args.limit,
                on_progress=_progress,
            )
        else:
            result = enrich_product_faqs(
                force=args.force,
                product_id=args.product_id,
                limit=args.limit,
                delay_seconds=max(args.delay, 0.0),
                concurrency=workers,
                on_progress=_progress,
            )
        print(f"Targeted: {result['targeted']}", flush=True)
        print(f"Enriched: {result['enriched']}", flush=True)
        print(f"Skipped (already had FAQ): {result['skipped']}", flush=True)
        final_stats = count_faq_status(sample_limit=0)
        print(
            f"Coverage now: {final_stats['with_faq']:,} / {final_stats['product_count']:,} products",
            flush=True,
        )
        if result["failed"]:
            print(f"Failed: {len(result['failed'])}", flush=True)
            for item in result["failed"][:20]:
                sku = item.get("sku") or item.get("id")
                print(
                    f"  - [{sku}] {item.get('title')}: {item.get('error')}",
                    flush=True,
                )
            if len(result["failed"]) > 20:
                print(f"  … and {len(result['failed']) - 20} more", flush=True)
            return 1 if result["enriched"] == 0 else 0
        return 0
    except (ProductFaqUnavailableError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        neo4j_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
