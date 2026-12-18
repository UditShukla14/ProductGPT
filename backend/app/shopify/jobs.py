"""Background Shopify sync job — fetch SQLite data, then finalize_shopify_graph."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

from app.shopify import ALL_RESOURCES
from app.shopify.client import ResourceName
from app.shopify.service import (
    build_shopify_client,
    finalize_shopify_graph,
    is_shopify_configured,
    should_rebuild_product_graph,
)
from app.shopify.storage import count_records
from app.shopify.sync import ResourceSyncResult, enrich_resource_details, sync_resources

logger = logging.getLogger(__name__)

JobState = Literal["idle", "running", "completed", "failed"]


@dataclass
class ShopifySyncJob:
    state: JobState = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    current_resource: str | None = None
    phase: str | None = None
    error: str | None = None
    requested_resources: list[str] = field(default_factory=list)
    results: list[ResourceSyncResult] = field(default_factory=list)
    graph_rebuilt: bool = False
    graph_stats: dict[str, Any] | None = None
    progress_page: int = 0
    progress_fetched: int = 0
    progress_message: str | None = None


_lock = threading.Lock()
_job = ShopifySyncJob()
_thread: threading.Thread | None = None


def get_sync_job() -> ShopifySyncJob:
    with _lock:
        return ShopifySyncJob(
            state=_job.state,
            started_at=_job.started_at,
            finished_at=_job.finished_at,
            current_resource=_job.current_resource,
            phase=_job.phase,
            error=_job.error,
            requested_resources=list(_job.requested_resources),
            results=list(_job.results),
            graph_rebuilt=_job.graph_rebuilt,
            graph_stats=dict(_job.graph_stats) if _job.graph_stats else None,
            progress_page=_job.progress_page,
            progress_fetched=_job.progress_fetched,
            progress_message=_job.progress_message,
        )


def is_sync_running() -> bool:
    with _lock:
        return _job.state == "running"


def _normalize_resources(
    resources: Sequence[ResourceName] | None,
) -> tuple[ResourceName, ...]:
    if not resources:
        return ALL_RESOURCES
    unique: list[ResourceName] = []
    seen: set[str] = set()
    for name in resources:
        if name not in ALL_RESOURCES:
            raise ValueError(f"Unsupported Shopify resource: {name}")
        if name in seen:
            continue
        seen.add(name)
        unique.append(name)
    return tuple(name for name in ALL_RESOURCES if name in seen)


def start_sync_job(
    *,
    resources: Sequence[ResourceName] | None = None,
    rebuild_graph: bool = True,
    fetch_from_api: bool = True,
) -> ShopifySyncJob:
    global _thread

    selected = _normalize_resources(resources)
    do_rebuild = should_rebuild_product_graph(selected, rebuild_graph)

    with _lock:
        if _job.state == "running":
            raise RuntimeError("A Shopify sync is already running on the server")
        if not is_shopify_configured() and fetch_from_api:
            raise RuntimeError(
                "Shopify API is not configured. Set SHOPIFY_API_BASE_URL, "
                "SHOPIFY_API_TOKEN, and SHOPIFY_API_SHOP_DOMAIN."
            )

        _job.state = "running"
        _job.started_at = datetime.now(timezone.utc)
        _job.finished_at = None
        _job.current_resource = None
        _job.phase = "starting"
        _job.error = None
        _job.requested_resources = list(selected)
        _job.results = []
        _job.graph_rebuilt = False
        _job.graph_stats = None
        _job.progress_page = 0
        _job.progress_fetched = 0
        _job.progress_message = None

    _thread = threading.Thread(
        target=_run_sync_job,
        kwargs={
            "resources": selected,
            "rebuild_graph": do_rebuild,
            "fetch_from_api": fetch_from_api,
        },
        name="shopify-sync",
        daemon=True,
    )
    _thread.start()
    return get_sync_job()


def start_product_enrich_job(
    *,
    skip_already_enriched: bool = True,
    rebuild_graph: bool = True,
) -> ShopifySyncJob:
    """Background GET /products/{id} for SQLite product rows. Poll /shopify/sync/status."""
    global _thread

    # Circular: product_faq_jobs imports is_sync_running from this module.
    from app.services.product_faq_jobs import is_faq_enrich_running

    if is_faq_enrich_running():
        raise RuntimeError(
            "FAQ enrichment is running. Wait for it to finish before starting product detail enrich."
        )

    with _lock:
        if _job.state == "running":
            raise RuntimeError("A Shopify sync is already running on the server")
        if not is_shopify_configured():
            raise RuntimeError(
                "Shopify API is not configured. Set SHOPIFY_API_BASE_URL, "
                "SHOPIFY_API_TOKEN, and SHOPIFY_API_SHOP_DOMAIN."
            )

        _job.state = "running"
        _job.started_at = datetime.now(timezone.utc)
        _job.finished_at = None
        _job.current_resource = "products"
        _job.phase = "enriching"
        _job.error = None
        _job.requested_resources = ["products"]
        _job.results = []
        _job.graph_rebuilt = False
        _job.graph_stats = None
        _job.progress_page = 0
        _job.progress_fetched = 0
        _job.progress_message = "products: enriching details from Worxstream…"

    _thread = threading.Thread(
        target=_run_product_enrich_job,
        kwargs={
            "skip_already_enriched": skip_already_enriched,
            "rebuild_graph": rebuild_graph,
        },
        name="shopify-product-enrich",
        daemon=True,
    )
    _thread.start()
    return get_sync_job()


def _set_job(**updates: Any) -> None:
    with _lock:
        for key, value in updates.items():
            setattr(_job, key, value)


def _on_resource_start(resource: str) -> None:
    _set_job(
        current_resource=resource,
        phase="syncing",
        progress_message=f"Fetching {resource} from Worxstream…",
    )


def _on_sync_page(resource: str, page: int, fetched: int) -> None:
    _set_job(
        phase="syncing",
        progress_page=page,
        progress_fetched=fetched,
        progress_message=f"{resource}: page {page}, {fetched:,} records",
    )


def _on_enrich_progress(
    resource: str,
    current: int,
    total: int,
    enriched: int,
    failed: int,
    skipped: int,
) -> None:
    _set_job(
        current_resource=resource,
        phase="enriching",
        progress_fetched=current,
        progress_message=(
            f"{resource}: enriching {current:,}/{total:,} "
            f"(details {enriched:,}, skipped {skipped:,}, failed {failed:,})"
        ),
    )


def _on_finalize_progress(phase: str, message: str | None) -> None:
    _set_job(
        phase=phase,
        current_resource=None if phase != "writing_accessories" else "option_sets",
        progress_message=message,
    )


def _run_sync_job(
    *,
    resources: tuple[ResourceName, ...],
    rebuild_graph: bool,
    fetch_from_api: bool,
) -> None:
    results: list[ResourceSyncResult] = []
    graph_rebuilt = False
    graph_stats: dict[str, Any] | None = None

    try:
        logger.info(
            "Shopify sync job (resources=%s, rebuild_graph=%s, fetch_from_api=%s)",
            ",".join(resources),
            rebuild_graph,
            fetch_from_api,
        )

        if fetch_from_api:
            with build_shopify_client() as client:
                results = sync_resources(
                    client,
                    resources,
                    on_resource_start=_on_resource_start,
                    on_page=_on_sync_page,
                    on_enrich_progress=_on_enrich_progress,
                )
        else:
            results = [
                ResourceSyncResult(
                    resource=resource,
                    fetched=0,
                    upserted=0,
                    total_in_db=count_records(resource),
                    status="completed",
                )
                for resource in resources
            ]

        failed = [result for result in results if result.status != "completed"]
        if failed:
            error = "; ".join(
                f"{result.resource}: {result.error or 'sync failed'}" for result in failed
            )
            _set_job(
                state="failed",
                finished_at=datetime.now(timezone.utc),
                phase=None,
                current_resource=None,
                results=results,
                error=error,
            )
            return

        finalized = finalize_shopify_graph(
            resources=resources,
            rebuild_graph=rebuild_graph,
            on_progress=_on_finalize_progress,
        )
        graph_rebuilt = finalized.graph_rebuilt
        graph_stats = finalized.graph_stats

        _set_job(
            state="completed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            current_resource=None,
            results=results,
            graph_rebuilt=graph_rebuilt,
            graph_stats=graph_stats,
            progress_message="Done",
        )
    except Exception as exc:
        logger.exception("Shopify sync job failed")
        _set_job(
            state="failed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            current_resource=None,
            results=results,
            error=str(exc),
        )


def _run_product_enrich_job(
    *,
    skip_already_enriched: bool,
    rebuild_graph: bool,
) -> None:
    results: list[ResourceSyncResult] = []
    try:
        logger.info(
            "Shopify product detail enrich job (skip_already_enriched=%s, rebuild_graph=%s)",
            skip_already_enriched,
            rebuild_graph,
        )

        def _on_progress(
            current: int,
            total: int,
            enriched: int,
            failed: int,
            skipped: int,
        ) -> None:
            _on_enrich_progress("products", current, total, enriched, failed, skipped)

        with build_shopify_client() as client:
            summary = enrich_resource_details(
                client,
                "products",
                skip_already_enriched=skip_already_enriched,
                on_progress=_on_progress,
            )

        status = "completed" if summary.failed == 0 else "completed_with_errors"
        results = [
            ResourceSyncResult(
                resource="products",
                fetched=0,
                upserted=summary.enriched,
                total_in_db=count_records("products"),
                status=status,
                details_fetched=summary.enriched,
                error=(
                    f"{summary.failed} detail request(s) failed after retries"
                    if summary.failed
                    else None
                ),
            )
        ]

        graph_rebuilt = False
        graph_stats: dict[str, Any] | None = None
        if rebuild_graph and summary.enriched > 0:
            finalized = finalize_shopify_graph(
                resources=("products",),
                rebuild_graph=True,
                on_progress=_on_finalize_progress,
            )
            graph_rebuilt = finalized.graph_rebuilt
            graph_stats = finalized.graph_stats

        _set_job(
            state="completed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            current_resource=None,
            results=results,
            graph_rebuilt=graph_rebuilt,
            graph_stats=graph_stats,
            progress_message="Done",
        )
    except Exception as exc:
        logger.exception("Shopify product detail enrich job failed")
        _set_job(
            state="failed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            current_resource=None,
            results=results,
            error=str(exc),
        )
