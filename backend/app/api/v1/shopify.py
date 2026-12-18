from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

import logging

from app.config import settings
from app.database import get_db
from app.shopify.service import finalize_shopify_graph
from app.shopify import ALL_RESOURCES
from app.shopify.graph.store import shopify_graph_store
from app.shopify.graph.schemas import (
    ShopifyGraphExploreRequest,
    ShopifyGraphExploreResponse,
    ShopifyGraphExportResponse,
    ShopifyGraphStats,
    ShopifyProductEnrichResponse,
    ShopifyProductEnrichStartRequest,
    ShopifySyncResourceResult,
    ShopifySyncResponse,
    ShopifySyncJobStatus,
    ShopifySyncStartRequest,
    ShopifySyncStartResponse,
    ShopifySyncStatusResponse,
)
from app.shopify.service import (
    build_shopify_client,
    is_shopify_configured,
    run_full_shopify_sync,
    run_product_enrichment,
)
from app.shopify.jobs import get_sync_job, is_sync_running, start_product_enrich_job, start_sync_job
from app.schemas.shopify_catalog import (
    FaqEnrichFailedItem,
    FaqEnrichJobStatus,
    FaqEnrichStartRequest,
    FaqEnrichStartResponse,
    FaqEnrichStatusResponse,
    ShopifyProductDetail,
    ShopifyProductExampleQuestionsResponse,
    ShopifyProductFaqResponse,
    ShopifyFaqItem,
    ShopifyProductSearchResponse,
    ShopifyProductSummary,
    ShopifyUiRecommendationsResponse,
)
from app.schemas.component_search import ComponentSearchResponse
from app.services.product_faq import (
    get_product_example_questions,
    get_product_faq_meta,
    product_exists_in_graph,
)
from app.services.product_faq_jobs import (
    get_faq_coverage,
    get_faq_enrich_job,
    is_faq_enrich_running,
    start_faq_enrich_job,
)
from app.services.product_graph_public import (
    ProductGraphUnavailableError,
    get_shopify_recommendations,
    product_graph_is_ready,
    search_products_graph,
)
from app.shopify.catalog import (
    clear_product_search_cache,
    get_product_detail,
    search_products,
)
from app.shopify.hvac_matchups import shopify_product_hvac_matchups

from app.shopify.storage import count_records

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/shopify", tags=["shopify"])


def _missing_shopify_config() -> list[str]:
    missing: list[str] = []
    if not settings.shopify_api_token:
        missing.append("SHOPIFY_API_TOKEN")
    if not settings.shopify_api_shop_domain:
        missing.append("SHOPIFY_API_SHOP_DOMAIN")
    if not settings.shopify_api_base_url:
        missing.append("SHOPIFY_API_BASE_URL")
    return missing


def _job_to_schema(job) -> ShopifySyncJobStatus:
    graph_stats = None
    if job.graph_stats:
        graph_stats = ShopifyGraphStats(**job.graph_stats)
    return ShopifySyncJobStatus(
        state=job.state,
        started_at=job.started_at.isoformat() if job.started_at else None,
        finished_at=job.finished_at.isoformat() if job.finished_at else None,
        current_resource=job.current_resource,
        phase=job.phase,
        error=job.error,
        requested_resources=list(job.requested_resources or []),
        results=[
            ShopifySyncResourceResult(
                resource=result.resource,
                fetched=result.fetched,
                upserted=result.upserted,
                details_fetched=result.details_fetched,
                total_in_db=result.total_in_db,
                status=result.status,
                error=result.error,
            )
            for result in job.results
        ],
        graph_rebuilt=job.graph_rebuilt,
        graph_stats=graph_stats,
        progress_page=getattr(job, "progress_page", 0) or 0,
        progress_fetched=getattr(job, "progress_fetched", 0) or 0,
        progress_message=getattr(job, "progress_message", None),
    )


def _faq_job_to_schema(job) -> FaqEnrichJobStatus:
    failed_items = [
        FaqEnrichFailedItem(
            id=str(item.get("id") or ""),
            sku=item.get("sku"),
            title=item.get("title"),
            error=str(item.get("error") or ""),
        )
        for item in (getattr(job, "failed_items", None) or [])
        if item.get("id")
    ]
    return FaqEnrichJobStatus(
        state=job.state,
        started_at=job.started_at,
        finished_at=job.finished_at,
        phase=job.phase,
        error=job.error,
        force=job.force,
        limit=job.limit,
        product_id=job.product_id,
        progress_current=job.progress_current,
        progress_total=job.progress_total,
        progress_message=job.progress_message,
        enriched=job.enriched,
        failed_count=job.failed_count,
        failed_items=failed_items,
        with_faq=job.with_faq,
        product_count=job.product_count,
        input_tokens=job.input_tokens,
        output_tokens=job.output_tokens,
        estimated_cost_usd=job.estimated_cost_usd,
        model=job.model,
    )


@router.get("/sync/status", response_model=ShopifySyncStatusResponse)
def sync_status() -> ShopifySyncStatusResponse:
    counts = {resource: count_records(resource) for resource in ALL_RESOURCES}
    return ShopifySyncStatusResponse(
        products=counts["products"],
        customers=counts["customers"],
        orders=counts["orders"],
        option_sets=counts.get("option_sets", 0),
        job=_job_to_schema(get_sync_job()),
    )


@router.post("/sync/start", response_model=ShopifySyncStartResponse, status_code=202)
def start_sync(
    payload: ShopifySyncStartRequest = Body(default_factory=ShopifySyncStartRequest),
) -> ShopifySyncStartResponse | JSONResponse:
    if not is_shopify_configured():
        missing = _missing_shopify_config()
        raise HTTPException(
            status_code=400,
            detail=f"Missing Shopify configuration: {', '.join(missing)}",
        )

    if is_sync_running():
        job = _job_to_schema(get_sync_job())
        return JSONResponse(
            status_code=409,
            content={
                "message": "A Shopify sync is already running on the server",
                "job": job.model_dump(),
            },
        )

    from app.services.product_faq_jobs import is_faq_enrich_running

    if is_faq_enrich_running():
        raise HTTPException(
            status_code=409,
            detail="FAQ enrichment is running. Wait for it to finish before starting a sync.",
        )

    try:
        job = start_sync_job(
            resources=payload.resources,
            rebuild_graph=payload.rebuild_graph,
            fetch_from_api=payload.fetch_from_api,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    resource_label = ", ".join(job.requested_resources) if job.requested_resources else "all"
    return ShopifySyncStartResponse(
        message=(
            f"Shopify sync started for {resource_label}. "
            "Poll /shopify/sync/status for progress."
        ),
        job=_job_to_schema(job),
    )


@router.get("/faq/status", response_model=FaqEnrichStatusResponse)
def faq_enrich_status() -> FaqEnrichStatusResponse:
    try:
        coverage = get_faq_coverage()
        job = _faq_job_to_schema(get_faq_enrich_job())
    except Exception as exc:
        logger.exception("FAQ status failed")
        raise HTTPException(
            status_code=503,
            detail="FAQ status temporarily unavailable. Try again in a few seconds.",
        ) from exc
    return FaqEnrichStatusResponse(
        product_count=coverage["product_count"],
        with_faq=coverage["with_faq"],
        without_faq=coverage["without_faq"],
        job=job,
    )


@router.post("/faq/enrich/start", response_model=FaqEnrichStartResponse, status_code=202)
def start_faq_enrich(
    payload: FaqEnrichStartRequest = Body(default_factory=FaqEnrichStartRequest),
) -> FaqEnrichStartResponse | JSONResponse:
    if is_faq_enrich_running():
        job = _faq_job_to_schema(get_faq_enrich_job())
        return JSONResponse(
            status_code=409,
            content={
                "message": "FAQ enrichment is already running on the server",
                "job": job.model_dump(),
            },
        )

    try:
        job = start_faq_enrich_job(
            force=payload.force,
            limit=payload.limit,
            product_id=payload.product_id,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("FAQ enrich start failed")
        raise HTTPException(
            status_code=503,
            detail="Could not start FAQ enrichment. Try again in a few seconds.",
        ) from exc

    scope = (
        f"product {payload.product_id}"
        if payload.product_id
        else f"up to {payload.limit} products"
        if payload.limit is not None
        else "all products missing FAQs"
    )
    return FaqEnrichStartResponse(
        message=f"FAQ enrichment started for {scope}. Poll /shopify/faq/status for progress.",
        job=_faq_job_to_schema(job),
    )


@router.post("/products/enrich/start", response_model=ShopifySyncStartResponse, status_code=202)
def start_product_detail_enrich(
    payload: ShopifyProductEnrichStartRequest = Body(
        default_factory=ShopifyProductEnrichStartRequest
    ),
) -> ShopifySyncStartResponse | JSONResponse:
    if not is_shopify_configured():
        missing = _missing_shopify_config()
        raise HTTPException(
            status_code=400,
            detail=f"Missing Shopify configuration: {', '.join(missing)}",
        )

    if is_sync_running():
        job = _job_to_schema(get_sync_job())
        return JSONResponse(
            status_code=409,
            content={
                "message": "A Shopify sync is already running on the server",
                "job": job.model_dump(),
            },
        )

    from app.services.product_faq_jobs import is_faq_enrich_running

    if is_faq_enrich_running():
        raise HTTPException(
            status_code=409,
            detail="FAQ enrichment is running. Wait for it to finish before starting product detail enrich.",
        )

    try:
        job = start_product_enrich_job(
            skip_already_enriched=payload.skip_already_enriched,
            rebuild_graph=payload.rebuild_graph,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return ShopifySyncStartResponse(
        message=(
            "Product detail enrich started (GET /products/{id} for SQLite rows). "
            "Poll /shopify/sync/status for progress."
        ),
        job=_job_to_schema(job),
    )


@router.get("/products/search", response_model=ShopifyProductSearchResponse)
def search_shopify_products(
    q: str = Query(..., min_length=2, description="Product title, SKU, tag, or id"),
    limit: int = Query(default=10, ge=1, le=25),
) -> ShopifyProductSearchResponse:
    """Autocomplete search — ProductGraph fulltext when Neo4j is ready."""
    if product_graph_is_ready():
        try:
            summaries = search_products_graph(q, limit=limit)
            return ShopifyProductSearchResponse(query=q, results=summaries)
        except ProductGraphUnavailableError:
            pass

    if count_records("products") == 0:
        raise HTTPException(
            status_code=503,
            detail="Shopify products database is empty. Run sync_shopify.py on the server first.",
        )
    results = search_products(q, limit=limit)
    return ShopifyProductSearchResponse(
        query=q,
        results=[ShopifyProductSummary(**item) for item in results],
    )


@router.get("/products/{product_id}", response_model=ShopifyProductDetail)
def get_shopify_product(product_id: str) -> ShopifyProductDetail:
    detail = get_product_detail(product_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")
    return ShopifyProductDetail(**detail)


@router.get(
    "/products/{product_id}/recommendations",
    response_model=ShopifyUiRecommendationsResponse,
    summary="Compatible accessories + similar products (ProductGraph-backed)",
)
def get_shopify_product_recommendations(
    product_id: str,
    similar_products_per_brand: int = Query(default=8, ge=1, le=20),
    matchups_limit: int = Query(default=25, ge=1, le=100),
) -> ShopifyUiRecommendationsResponse:
    """Full product card summaries for the admin UI.

    Compatible accessories (bought_together) include one product per option-set
    category (element label).
    """
    if not product_graph_is_ready():
        raise HTTPException(
            status_code=503,
            detail="ProductGraphNode is not available. Ensure Neo4j is running with the merged product graph.",
        )
    try:
        result = get_shopify_recommendations(
            product_id,
            full=True,
            similar_products_per_brand=similar_products_per_brand,
            matchups_limit=matchups_limit,
        )
    except ProductGraphUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail=f"Product '{product_id}' not found"
        ) from exc

    assert isinstance(result, ShopifyUiRecommendationsResponse)
    return result


@router.get("/products/{product_id}/matchups", response_model=ComponentSearchResponse)
def get_shopify_product_matchups(
    product_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    prefer_higher_seer: bool = True,
    db: Session = Depends(get_db),
) -> ComponentSearchResponse:
    detail = get_product_detail(product_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")
    return shopify_product_hvac_matchups(
        db,
        product_id,
        limit=limit,
        offset=offset,
        prefer_higher_seer=prefer_higher_seer,
    )


@router.get("/products/{product_id}/faq", response_model=ShopifyProductFaqResponse)
def get_shopify_product_faq(product_id: str) -> ShopifyProductFaqResponse:
    """FAQ Q&A stored on ProductGraphNode (type:faq via HAS_FAQ)."""
    detail = get_product_detail(product_id)
    if detail is None and not product_exists_in_graph(product_id):
        raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")

    meta = get_product_faq_meta(product_id)
    faq_items = meta.get("items") or []
    return ShopifyProductFaqResponse(
        product_id=str(detail["id"] if detail else product_id),
        items=[ShopifyFaqItem(**item) for item in faq_items],
        source=meta.get("source"),
        generated_at=meta.get("generated_at"),
    )


@router.get(
    "/products/{product_id}/example-questions",
    response_model=ShopifyProductExampleQuestionsResponse,
)
def get_shopify_product_example_questions(
    product_id: str,
) -> ShopifyProductExampleQuestionsResponse:
    """Chat example prompts grounded in product specs/notes/accessories/FAQ."""
    detail = get_product_detail(product_id)
    if detail is None and not product_exists_in_graph(product_id):
        raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")

    return ShopifyProductExampleQuestionsResponse(
        product_id=str(detail["id"] if detail else product_id),
        example_questions=get_product_example_questions(product_id),
    )


@router.get("/health")
def shopify_health() -> dict:
    if not is_shopify_configured():
        missing = _missing_shopify_config()
        raise HTTPException(
            status_code=400,
            detail=f"Missing Shopify configuration: {', '.join(missing)}",
        )
    try:
        with build_shopify_client() as client:
            return client.verify_connection()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/sync", response_model=ShopifySyncResponse)
def run_sync(
    rebuild_graph: bool = True,
    background: bool = Query(
        default=True,
        description="Run sync in a background server thread (recommended). Set false to block until complete.",
    ),
) -> ShopifySyncResponse | JSONResponse:
    if not is_shopify_configured():
        missing = _missing_shopify_config()
        raise HTTPException(
            status_code=400,
            detail=f"Missing Shopify configuration: {', '.join(missing)}",
        )

    if background:
        if is_sync_running():
            raise HTTPException(status_code=409, detail="A Shopify sync is already running on the server")
        try:
            start_sync_job(rebuild_graph=rebuild_graph)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(
            status_code=202,
            content={
                "message": "Shopify sync started on the server",
                "job": _job_to_schema(get_sync_job()).model_dump(),
            },
        )

    results = run_full_shopify_sync(rebuild_graph=rebuild_graph)

    graph_stats = shopify_graph_store.get_stats() if shopify_graph_store.is_ready else None
    return ShopifySyncResponse(
        results=[
            ShopifySyncResourceResult(
                resource=result.resource,
                fetched=result.fetched,
                upserted=result.upserted,
                details_fetched=result.details_fetched,
                total_in_db=result.total_in_db,
                status=result.status,
                error=result.error,
            )
            for result in results
        ],
        graph_rebuilt=rebuild_graph and all(result.status == "completed" for result in results),
        graph_stats=graph_stats,
    )


@router.post("/products/enrich", response_model=ShopifyProductEnrichResponse)
def enrich_products(
    product_ids: list[str] | None = Query(
        default=None,
        description="Specific Shopify product ids to enrich (e.g. 9785832472867). Omit to enrich all stored products.",
    ),
    rebuild_graph: bool = True,
    skip_already_enriched: bool = True,
) -> ShopifyProductEnrichResponse:
    if not is_shopify_configured():
        missing = _missing_shopify_config()
        raise HTTPException(
            status_code=400,
            detail=f"Missing Shopify configuration: {', '.join(missing)}",
        )

    result = run_product_enrichment(
        product_ids=product_ids,
        rebuild_graph=rebuild_graph,
        skip_already_enriched=skip_already_enriched,
    )
    if result.status == "failed":
        raise HTTPException(status_code=502, detail=result.error or "Product enrichment failed")

    graph_stats = shopify_graph_store.get_stats() if shopify_graph_store.is_ready else None
    return ShopifyProductEnrichResponse(
        enriched=result.enriched,
        failed=result.failed,
        skipped=result.skipped,
        total_in_db=result.total_in_db,
        product_ids=result.product_ids,
        status=result.status,
        graph_rebuilt=rebuild_graph and result.enriched > 0,
        graph_stats=graph_stats,
        error=result.error,
    )


@router.post("/graph/rebuild", response_model=ShopifyGraphStats)
def rebuild_graph() -> ShopifyGraphStats:
    try:
        result = finalize_shopify_graph(
            resources=("products", "customers", "orders", "option_sets"),
            rebuild_graph=True,
        )
        if not shopify_graph_store.is_ready:
            shopify_graph_store.rebuild()
        return shopify_graph_store.get_stats()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/graph/stats", response_model=ShopifyGraphStats)
def graph_stats() -> ShopifyGraphStats:
    if not shopify_graph_store.is_ready:
        raise HTTPException(status_code=503, detail="Shopify knowledge graph is not built yet")
    return shopify_graph_store.get_stats()


@router.post("/graph/explore", response_model=ShopifyGraphExploreResponse)
def explore_graph(payload: ShopifyGraphExploreRequest) -> ShopifyGraphExploreResponse:
    if not shopify_graph_store.is_ready:
        raise HTTPException(status_code=503, detail="Shopify knowledge graph is not built yet")
    try:
        return shopify_graph_store.explore(payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/graph/export", response_model=ShopifyGraphExportResponse)
def export_graph(limit: int | None = None) -> ShopifyGraphExportResponse:
    if not shopify_graph_store.is_ready:
        raise HTTPException(status_code=503, detail="Shopify knowledge graph is not built yet")
    if limit is not None and limit < 1:
        raise HTTPException(status_code=400, detail="limit must be >= 1")
    return shopify_graph_store.export_graph(limit=limit)
