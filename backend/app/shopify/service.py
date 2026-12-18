"""Shopify sync orchestration: API fetch → SQLite → ProductGraph finalize."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.config import settings
from app.database import SessionLocal
from app.knowledge_graph.unified import unified_neo4j_graph_store
from app.services.r32_graph_sync import sync_r32_specs_to_graph
from app.shopify.catalog import clear_product_search_cache
from app.services.product_graph_public import clear_product_type_caches
from app.shopify.client import ResourceName, ShopifyApiClient
from app.shopify.graph.schemas import ShopifyGraphStats
from app.shopify.graph.store import shopify_graph_store
from app.shopify.option_sets import sync_product_accessories_to_graph
from app.shopify.storage import SHOPIFY_DATA_DIR, count_records, list_shopify_ids
from app.shopify.sync import ALL_RESOURCES, ResourceSyncResult, enrich_resource_details, sync_resources

logger = logging.getLogger(__name__)

ProgressFn = Callable[[str, str | None], None]


@dataclass
class ResourceEnrichResult:
    resource: ResourceName
    enriched: int
    failed: int
    skipped: int
    total_in_db: int
    resource_ids: list[str]
    status: str
    error: str | None = None


@dataclass
class ProductEnrichResult:
    enriched: int
    failed: int
    skipped: int
    total_in_db: int
    product_ids: list[str]
    status: str
    error: str | None = None


@dataclass
class FinalizeResult:
    graph_rebuilt: bool
    graph_stats: dict[str, Any] | None
    accessory_stats: dict[str, int] | None


def is_shopify_configured() -> bool:
    return bool(
        settings.shopify_api_base_url
        and settings.shopify_api_token
        and settings.shopify_api_shop_domain
    )


def shopify_data_is_empty() -> bool:
    return all(count_records(resource) == 0 for resource in ALL_RESOURCES)


def build_shopify_client() -> ShopifyApiClient:
    if not is_shopify_configured():
        raise RuntimeError(
            "Shopify API is not configured. Set SHOPIFY_API_BASE_URL, "
            "SHOPIFY_API_TOKEN, and SHOPIFY_API_SHOP_DOMAIN in backend/.env"
        )
    return ShopifyApiClient(
        base_url=settings.shopify_api_base_url,
        token=settings.shopify_api_token,
        shop_domain=settings.shopify_api_shop_domain,
        page_limit=settings.shopify_api_page_limit,
        requests_per_minute=settings.shopify_api_requests_per_minute,
        timeout_seconds=settings.shopify_api_timeout_seconds,
    )


def should_rebuild_product_graph(
    resources: tuple[ResourceName, ...],
    rebuild_graph: bool,
) -> bool:
    if not rebuild_graph:
        return False
    return "products" in resources or set(resources) == set(ALL_RESOURCES)


def should_sync_accessories(resources: tuple[ResourceName, ...]) -> bool:
    return "option_sets" in resources


def finalize_shopify_graph(
    *,
    resources: tuple[ResourceName, ...],
    rebuild_graph: bool,
    on_progress: ProgressFn | None = None,
) -> FinalizeResult:
    """Standard post-fetch steps: ProductGraph rebuild, R32 specs, HAS_ACCESSORY edges."""
    graph_stats: dict[str, Any] | None = None
    accessory_stats: dict[str, int] | None = None
    graph_rebuilt = False

    if rebuild_graph:
        if on_progress:
            on_progress("rebuilding_graph", "Rebuilding ProductGraph from SQLite + HVAC…")
        db = SessionLocal()
        try:
            graph_stats = unified_neo4j_graph_store.rebuild(db)
            sync_r32_specs_to_graph(db)
            graph_rebuilt = True
            logger.info(
                "ProductGraph rebuild complete: %s nodes, %s edges",
                graph_stats.get("node_count"),
                graph_stats.get("edge_count"),
            )
        finally:
            db.close()
        # Keep legacy ShopifyNode explore graph in sync for /shopify/graph/* APIs.
        shopify_graph_store.rebuild()

    if should_sync_accessories(resources):
        if on_progress:
            on_progress("writing_accessories", "Writing compatible accessory links…")

        def _on_batch(batch_index: int, total_batches: int) -> None:
            if on_progress:
                on_progress(
                    "writing_accessories",
                    f"Writing accessory links ({batch_index}/{total_batches})…",
                )

        accessory_stats = sync_product_accessories_to_graph(on_batch=_on_batch)
        logger.info("HAS_ACCESSORY sync: %s", accessory_stats)

    if "products" in resources:
        clear_product_search_cache()
        clear_product_type_caches()

    return FinalizeResult(
        graph_rebuilt=graph_rebuilt,
        graph_stats=graph_stats,
        accessory_stats=accessory_stats,
    )


def run_full_shopify_sync(*, rebuild_graph: bool = True) -> list[ResourceSyncResult]:
    """CLI: fetch all resources, then standard finalize."""
    SHOPIFY_DATA_DIR.mkdir(parents=True, exist_ok=True)
    with build_shopify_client() as client:
        results = sync_resources(client, ALL_RESOURCES)

    if rebuild_graph and all(result.status == "completed" for result in results):
        finalize_shopify_graph(resources=ALL_RESOURCES, rebuild_graph=True)

    return results


def run_full_shopify_pipeline(
    *,
    skip_already_enriched: bool = True,
) -> tuple[list[ResourceSyncResult], list[ResourceEnrichResult], ShopifyGraphStats | None]:
    """CLI: list sync → enrich all → standard finalize."""
    SHOPIFY_DATA_DIR.mkdir(parents=True, exist_ok=True)
    with build_shopify_client() as client:
        sync_results = sync_resources(client, ALL_RESOURCES, enrich_details=False)

    if any(result.status != "completed" for result in sync_results):
        failed = [result.resource for result in sync_results if result.status != "completed"]
        raise RuntimeError(f"Shopify list sync failed for: {', '.join(failed)}")

    enrich_results: list[ResourceEnrichResult] = []
    for resource in ALL_RESOURCES:
        enrich_results.append(
            run_resource_enrichment(
                resource,
                rebuild_graph=False,
                skip_already_enriched=skip_already_enriched,
            )
        )

    finalized = finalize_shopify_graph(resources=ALL_RESOURCES, rebuild_graph=True)
    stats = None
    if finalized.graph_stats:
        stats = shopify_graph_store.get_stats()
    return sync_results, enrich_results, stats


def run_resource_enrichment(
    resource: ResourceName,
    *,
    resource_ids: list[str] | None = None,
    rebuild_graph: bool = True,
    skip_already_enriched: bool = True,
) -> ResourceEnrichResult:
    """Fetch GET /{resource}/{id} for stored records and upsert detail payloads."""
    SHOPIFY_DATA_DIR.mkdir(parents=True, exist_ok=True)
    ids_to_enrich = resource_ids if resource_ids is not None else list_shopify_ids(resource)

    if not ids_to_enrich:
        return ResourceEnrichResult(
            resource=resource,
            enriched=0,
            failed=0,
            skipped=0,
            total_in_db=count_records(resource),
            resource_ids=[],
            status="completed",
        )

    try:
        with build_shopify_client() as client:
            summary = enrich_resource_details(
                client,
                resource,
                resource_ids=ids_to_enrich,
                skip_already_enriched=skip_already_enriched,
            )

        if rebuild_graph and summary.enriched > 0 and resource == "products":
            finalize_shopify_graph(resources=(resource,), rebuild_graph=True)

        status = "completed" if summary.failed == 0 else "completed_with_errors"
        return ResourceEnrichResult(
            resource=resource,
            enriched=summary.enriched,
            failed=summary.failed,
            skipped=summary.skipped,
            total_in_db=count_records(resource),
            resource_ids=ids_to_enrich,
            status=status,
            error=(
                f"{summary.failed} detail request(s) failed after retries"
                if summary.failed
                else None
            ),
        )
    except Exception as exc:
        logger.exception("Shopify %s enrichment failed", resource)
        return ResourceEnrichResult(
            resource=resource,
            enriched=0,
            failed=0,
            skipped=0,
            total_in_db=count_records(resource),
            resource_ids=ids_to_enrich,
            status="failed",
            error=str(exc),
        )


def run_product_enrichment(
    *,
    product_ids: list[str] | None = None,
    rebuild_graph: bool = True,
    skip_already_enriched: bool = True,
) -> ProductEnrichResult:
    result = run_resource_enrichment(
        "products",
        resource_ids=product_ids,
        rebuild_graph=rebuild_graph,
        skip_already_enriched=skip_already_enriched,
    )
    return ProductEnrichResult(
        enriched=result.enriched,
        failed=result.failed,
        skipped=result.skipped,
        total_in_db=result.total_in_db,
        product_ids=result.resource_ids,
        status=result.status,
        error=result.error,
    )
