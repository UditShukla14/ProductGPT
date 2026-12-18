from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ShopifyVariantSummary(BaseModel):
    id: str | None = None
    sku: str | None = None
    title: str | None = None
    price: str | None = None
    inventory_quantity: int | None = None
    available_for_sale: bool | None = None


class ShopifyProductSummary(BaseModel):
    id: str
    title: str
    vendor: str | None = None
    product_type: str | None = None
    sku: str | None = None
    price: str | None = None
    image_url: str | None = None
    status: str | None = None
    handle: str | None = None


class ShopifyProductDetail(ShopifyProductSummary):
    shopify_gid: str | None = None
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    specs: dict[str, str | int | float] = Field(default_factory=dict)
    inventory_quantity: int | None = None
    available_for_sale: bool | None = None
    variants: list[ShopifyVariantSummary] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class ShopifyProductSearchResponse(BaseModel):
    query: str
    results: list[ShopifyProductSummary]


class ShopifyProductRecommendation(BaseModel):
    product: ShopifyProductSummary
    order_count: int | None = None
    reason: str | None = None


class ShopifyProductRecommendationsResponse(BaseModel):
    product_id: str
    items: list[ShopifyProductRecommendation]


class ShopifyCategoryBrandGroup(BaseModel):
    vendor: str
    logo: str | None = None
    products: list[ShopifyProductSummary]


class ShopifySameCategoryByBrandResponse(BaseModel):
    product_id: str
    category: str | None = None
    current_vendor: str | None = None
    match_keywords: list[str] = Field(default_factory=list)
    brands: list[ShopifyCategoryBrandGroup] = Field(default_factory=list)


class ShopifyPublicProductRef(BaseModel):
    """Minimal product identity for slim (full=false) API consumers."""

    id: str
    handle: str | None = None
    status: str | None = None


class ShopifyPublicBrandGroup(BaseModel):
    vendor: str
    logo: str | None = None
    products: list[ShopifyPublicProductRef] = Field(default_factory=list)


class ShopifyPublicSimilarProducts(BaseModel):
    product_id: str
    current_vendor: str | None = None
    brands: list[ShopifyPublicBrandGroup] = Field(default_factory=list)


class ShopifyPublicMatchups(BaseModel):
    query: str
    similar_matchups: list[ShopifyPublicProductRef] = Field(default_factory=list)


class ShopifyUiRecommendationsResponse(BaseModel):
    """Full card summaries (full=true) for admin UI / rich consumers."""

    product_id: str
    bought_together: list[ShopifyProductRecommendation] = Field(default_factory=list)
    similar_products: ShopifySameCategoryByBrandResponse
    matchups: ShopifyPublicMatchups = Field(
        default_factory=lambda: ShopifyPublicMatchups(query="", similar_matchups=[])
    )


class ShopifyPublicProductResponse(BaseModel):
    """Slim Shopify recommendations: id/handle refs only (+ brand logo)."""

    product_id: str
    product: ShopifyPublicProductRef
    bought_together: list[ShopifyPublicProductRef] = Field(default_factory=list)
    similar_products: ShopifyPublicSimilarProducts
    matchups: ShopifyPublicMatchups


class ShopifyFaqItem(BaseModel):
    question: str
    answer: str


class ShopifyProductFaqResponse(BaseModel):
    product_id: str
    items: list[ShopifyFaqItem] = Field(default_factory=list)
    source: str | None = None
    generated_at: str | None = None


class ShopifyProductExampleQuestionsResponse(BaseModel):
    product_id: str
    example_questions: list[str] = Field(default_factory=list)


class FaqEnrichFailedItem(BaseModel):
    id: str
    sku: str | None = None
    title: str | None = None
    error: str


class FaqEnrichJobStatus(BaseModel):
    state: Literal["idle", "running", "completed", "failed"] = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    phase: str | None = None
    error: str | None = None
    force: bool = False
    limit: int | None = None
    product_id: str | None = None
    progress_current: int = 0
    progress_total: int = 0
    progress_message: str | None = None
    enriched: int = 0
    failed_count: int = 0
    failed_items: list[FaqEnrichFailedItem] = Field(default_factory=list)
    with_faq: int = 0
    product_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = None
    model: str | None = None


class FaqEnrichStatusResponse(BaseModel):
    product_count: int = 0
    with_faq: int = 0
    without_faq: int = 0
    job: FaqEnrichJobStatus


class FaqEnrichStartRequest(BaseModel):
    force: bool = False
    limit: int | None = Field(
        default=None,
        ge=1,
        description="Max products to enrich this run. Omit to process all products missing FAQs.",
    )
    product_id: str | None = Field(
        default=None,
        description="Enrich a single Shopify product id only.",
    )


class FaqEnrichStartResponse(BaseModel):
    message: str
    job: FaqEnrichJobStatus


ShopifyRecommendationsResponse = ShopifyPublicProductResponse | ShopifyUiRecommendationsResponse
