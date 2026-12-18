from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.auth import verify_public_api_token
from app.database import get_db
from app.schemas.chat import ChatFeedbackRequest, ChatFeedbackResponse, ChatMessageRequest
from app.schemas.public_api import ComponentType, ProductLookupQuery, ProductLookupResponse
from app.schemas.shopify_catalog import (
    ShopifyFaqItem,
    ShopifyProductFaqResponse,
    ShopifyPublicProductResponse,
)
from app.services.chat.feedback import (
    ChatFeedbackUnavailableError,
    get_chat_feedback,
    set_chat_rating,
)
from app.services.chat.stream import stream_chat_messages
from app.services.graph_component_search import GraphSearchUnavailableError, graph_search_is_ready
from app.services.product_faq import (
    get_product_faq_meta,
    product_exists_in_graph,
)
from app.services.product_graph_public import (
    ProductGraphUnavailableError,
    get_shopify_recommendations,
    product_graph_is_ready,
)
from app.services.product_lookup import lookup_product

router = APIRouter(
    prefix="/public",
    tags=["public"],
    dependencies=[Depends(verify_public_api_token)],
)


@router.get("/products/{product_id}", response_model=ProductLookupResponse)
def get_product_matchups(
    product_id: str,
    component_type: ComponentType = Query(default="auto"),
    equipment_category: str | None = None,
    refrigerant_type: str | None = None,
    flow: str | None = None,
    coil_width: str | None = None,
    furnace_width: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    prefer_higher_seer: bool = True,
    db: Session = Depends(get_db),
) -> ProductLookupResponse:
    query = product_id.strip()
    if not query:
        raise HTTPException(status_code=400, detail="product_id is required")

    params = ProductLookupQuery(
        component_type=component_type,
        equipment_category=equipment_category,
        refrigerant_type=refrigerant_type,
        flow=flow,
        coil_width=coil_width,
        furnace_width=furnace_width,
        limit=limit,
        offset=offset,
        prefer_higher_seer=prefer_higher_seer,
    )
    if not graph_search_is_ready():
        raise HTTPException(
            status_code=503,
            detail="Neo4j product graph is not available. Ensure Neo4j is running and synced.",
        )
    try:
        return lookup_product(db, query, params)
    except GraphSearchUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get(
    "/shopify/products/{product_id}",
    response_model=ShopifyPublicProductResponse,
    summary="Compatible accessories, similar products & matchups (ProductGraph)",
)
def get_shopify_product_recommendations(
    product_id: str,
    similar_products_per_brand: int = Query(
        default=8,
        ge=1,
        le=20,
        alias="other_options_per_brand",
    ),
    matchups_limit: int = Query(default=25, ge=1, le=100),
    prefer_higher_seer: bool = Query(default=True),
) -> ShopifyPublicProductResponse:
    """Serve slim Shopify recommendations from ProductGraphNode.

    Always returns id/handle refs (+ brand logo, graph matchups). Compatible
    accessories (bought_together) include one product per option-set category.
    """
    del prefer_higher_seer  # kept for API compatibility; ranking uses shared components
    if not product_graph_is_ready():
        raise HTTPException(
            status_code=503,
            detail="ProductGraphNode is not available. Ensure Neo4j is running with the merged product graph.",
        )

    try:
        result = get_shopify_recommendations(
            product_id,
            full=False,
            similar_products_per_brand=similar_products_per_brand,
            matchups_limit=matchups_limit,
        )
    except ProductGraphUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail=f"Product '{product_id}' not found"
        ) from exc

    assert isinstance(result, ShopifyPublicProductResponse)
    return result


@router.get(
    "/shopify/products/{product_id}/faq",
    response_model=ShopifyProductFaqResponse,
    summary="Product FAQ (ProductGraphNode type:faq)",
)
def get_public_shopify_product_faq(product_id: str) -> ShopifyProductFaqResponse:
    """Return Claude-generated FAQ Q&A for a Shopify product from the graph."""
    if not product_graph_is_ready():
        raise HTTPException(
            status_code=503,
            detail="ProductGraphNode is not available. Ensure Neo4j is running with the merged product graph.",
        )
    if not product_exists_in_graph(product_id):
        raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")

    meta = get_product_faq_meta(product_id)
    faq_items = meta.get("items") or []
    return ShopifyProductFaqResponse(
        product_id=product_id.strip(),
        items=[ShopifyFaqItem(**item) for item in faq_items],
        source=meta.get("source"),
        generated_at=meta.get("generated_at"),
    )


@router.post(
    "/chat/messages",
    summary="Claude chat (SSE) — optional product scope",
    response_class=StreamingResponse,
)
def post_public_chat_message(
    payload: ChatMessageRequest, db: Session = Depends(get_db)
) -> StreamingResponse:
    """Bearer-authenticated chat. Same behavior as internal `/chat/messages`.

    Optional `product_id`: when set, answers are scoped to that Shopify product;
    when omitted, general HVAC/Shopify catalog tools are used.
    Streams SSE events: `token`, `retrieval`, `done`, `error`.
    The final `done` event includes `message_id` for like/dislike feedback.
    Never answers pricing questions.
    """
    return stream_chat_messages(db, payload, source="public")


def _public_feedback_http_error(exc: ChatFeedbackUnavailableError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@router.post(
    "/chat/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Like or dislike a public chat response",
)
def post_public_chat_feedback(
    message_id: UUID, payload: ChatFeedbackRequest
) -> ChatFeedbackResponse:
    try:
        doc = set_chat_rating(
            str(message_id), payload.rating, product_id=payload.product_id
        )
    except ChatFeedbackUnavailableError as exc:
        raise _public_feedback_http_error(exc) from exc
    return ChatFeedbackResponse(**doc)


@router.delete(
    "/chat/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Clear like/dislike on a public chat response",
)
def delete_public_chat_feedback(message_id: UUID) -> ChatFeedbackResponse:
    try:
        doc = set_chat_rating(str(message_id), None)
    except ChatFeedbackUnavailableError as exc:
        raise _public_feedback_http_error(exc) from exc
    return ChatFeedbackResponse(**doc)


@router.get(
    "/chat/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Get like/dislike for a public chat response",
)
def get_public_chat_feedback(message_id: UUID) -> ChatFeedbackResponse:
    try:
        doc = get_chat_feedback(str(message_id))
    except ChatFeedbackUnavailableError as exc:
        raise _public_feedback_http_error(exc) from exc
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found")
    return ChatFeedbackResponse(**doc)
