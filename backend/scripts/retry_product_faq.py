#!/usr/bin/env python3
"""Retry FAQ generation for a list of SKUs (e.g. JSON-parse failures).

Resolves each SKU to a Shopify product id in Neo4j, then runs FAQ enrichment
one product at a time and prints a summary report.

Run on the droplet:

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/retry_product_faq.py --file /tmp/failed_skus.txt

  docker compose -f docker-compose.prod.yml exec backend \\
    python scripts/retry_product_faq.py GZV6SA4210 TH6110D1021 WR-CAPEA4830C3

Paste SKUs one per line into failed_skus.txt on the server, or pass them as args.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.config import settings
from app.knowledge_graph.neo4j_client import neo4j_client
from app.services.product_faq import (
    ProductFaqUnavailableError,
    enrich_product_faqs,
    get_product_faq,
)


@dataclass
class SkuLookup:
    sku: str
    product_id: str | None
    title: str | None
    vendor: str | None


@dataclass
class SkuRetryResult:
    sku: str
    product_id: str | None
    title: str | None
    status: str  # ok | failed | not_found
    detail: str
    faq_count: int = 0


def _normalize_sku(value: str) -> str:
    return value.strip().upper()


def _load_skus(*, file_path: Path | None, argv: list[str]) -> list[str]:
    skus: list[str] = []
    if file_path is not None:
        text = file_path.read_text(encoding="utf-8")
        for line in text.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            # Allow "SKU · title — error" paste from Settings UI.
            sku = raw.split(" · ", 1)[0].strip()
            if sku:
                skus.append(_normalize_sku(sku))
    for item in argv:
        sku = item.split(" · ", 1)[0].strip()
        if sku:
            skus.append(_normalize_sku(sku))

    seen: set[str] = set()
    unique: list[str] = []
    for sku in skus:
        if sku in seen:
            continue
        seen.add(sku)
        unique.append(sku)
    return unique


def lookup_product_by_sku(sku: str) -> SkuLookup:
    normalized = _normalize_sku(sku)
    with neo4j_client.session() as session:
        row = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE toUpper(coalesce(p.sku, '')) = $sku
               OR toUpper(coalesce(p.model, '')) = $sku
            RETURN toString(p.shopify_id) AS product_id,
                   p.title AS title,
                   p.vendor AS vendor
            LIMIT 1
            """,
            sku=normalized,
        ).single()
        if row is None:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})-[:HAS_VARIANT]->(v:ProductGraphNode {type:'variant'})
                WHERE toUpper(coalesce(v.sku, '')) = $sku
                RETURN toString(p.shopify_id) AS product_id,
                       p.title AS title,
                       p.vendor AS vendor
                ORDER BY coalesce(v.position, 999999)
                LIMIT 1
                """,
                sku=normalized,
            ).single()
    if row is None:
        return SkuLookup(sku=normalized, product_id=None, title=None, vendor=None)
    return SkuLookup(
        sku=normalized,
        product_id=str(row.get("product_id") or "").strip() or None,
        title=str(row.get("title") or "").strip() or None,
        vendor=str(row.get("vendor") or "").strip() or None,
    )


def retry_sku(sku: str, *, delay_seconds: float, force: bool) -> SkuRetryResult:
    lookup = lookup_product_by_sku(sku)
    if not lookup.product_id:
        return SkuRetryResult(
            sku=lookup.sku,
            product_id=None,
            title=lookup.title,
            status="not_found",
            detail="No ProductGraphNode match for SKU (checked p.sku, p.model, variant.sku)",
        )

    print(f"\n=== [{lookup.sku}] product_id={lookup.product_id} ===", flush=True)
    if lookup.title:
        print(f"    {lookup.title}", flush=True)

    try:
        result = enrich_product_faqs(
            product_id=lookup.product_id,
            force=force,
            delay_seconds=delay_seconds,
            concurrency=1,
            on_progress=lambda message: print(f"    {message}", flush=True),
        )
    except Exception as exc:  # noqa: BLE001 — report per-SKU failure in batch script
        return SkuRetryResult(
            sku=lookup.sku,
            product_id=lookup.product_id,
            title=lookup.title,
            status="failed",
            detail=str(exc),
        )

    failed = result.get("failed") or []
    enriched = int(result.get("enriched", 0))
    if enriched > 0:
        faq_count = len(get_product_faq(lookup.product_id))
        return SkuRetryResult(
            sku=lookup.sku,
            product_id=lookup.product_id,
            title=lookup.title,
            status="ok",
            detail=f"saved {faq_count} FAQ item(s)",
            faq_count=faq_count,
        )

    if failed:
        item = failed[0]
        return SkuRetryResult(
            sku=lookup.sku,
            product_id=lookup.product_id,
            title=lookup.title or str(item.get("title") or ""),
            status="failed",
            detail=str(item.get("error") or "unknown error"),
        )

    return SkuRetryResult(
        sku=lookup.sku,
        product_id=lookup.product_id,
        title=lookup.title,
        status="failed",
        detail="no FAQ written (product may already have FAQ content)",
    )


def _print_report(results: list[SkuRetryResult]) -> None:
    ok = [r for r in results if r.status == "ok"]
    failed = [r for r in results if r.status == "failed"]
    missing = [r for r in results if r.status == "not_found"]

    print("\n=== Retry report ===", flush=True)
    print(f"Total: {len(results)}  OK: {len(ok)}  Failed: {len(failed)}  Not found: {len(missing)}", flush=True)
    print(flush=True)
    print(f"{'SKU':<22} {'PRODUCT_ID':<14} {'STATUS':<10} DETAIL", flush=True)
    print("-" * 100, flush=True)
    for row in results:
        pid = row.product_id or "-"
        detail = row.detail.replace("\n", " ")
        if len(detail) > 70:
            detail = f"{detail[:67]}…"
        print(f"{row.sku:<22} {pid:<14} {row.status:<10} {detail}", flush=True)

    if failed:
        print("\nFailed SKUs:", flush=True)
        for row in failed:
            print(f"  - {row.sku} ({row.product_id or 'no id'}): {row.detail}", flush=True)

    if missing:
        print("\nNot found in graph:", flush=True)
        for row in missing:
            print(f"  - {row.sku}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolve SKUs to Shopify product ids and retry FAQ generation."
    )
    parser.add_argument(
        "skus",
        nargs="*",
        help="SKUs to retry (optional if --file is set)",
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="Text file with one SKU per line (Settings failed-list paste OK)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds between SKU retries (default: 0.5)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate even when FAQ content already exists",
    )
    args = parser.parse_args()

    skus = _load_skus(file_path=args.file, argv=args.skus)
    if not skus:
        print("No SKUs provided. Pass SKUs as args or use --file.", file=sys.stderr)
        return 1

    if not settings.anthropic_api_key.strip():
        print("ERROR: ANTHROPIC_API_KEY is not configured.", file=sys.stderr)
        return 1

    try:
        if not neo4j_client.connect():
            print("Could not connect to Neo4j.", file=sys.stderr)
            return 1

        print(f"Retrying FAQ for {len(skus)} SKU(s)…", flush=True)
        results: list[SkuRetryResult] = []
        for index, sku in enumerate(skus, start=1):
            print(f"\n[{index}/{len(skus)}] SKU {sku}", flush=True)
            results.append(
                retry_sku(sku, delay_seconds=max(args.delay, 0.0), force=args.force)
            )

        _print_report(results)
        failed_count = sum(1 for r in results if r.status != "ok")
        return 1 if failed_count else 0
    except (ProductFaqUnavailableError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        neo4j_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
