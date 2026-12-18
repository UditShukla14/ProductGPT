"""Active-only Shopify recommendation projections (no Neo4j)."""

from __future__ import annotations

from app.schemas.shopify_catalog import (
    ShopifyCategoryBrandGroup,
    ShopifyProductRecommendation,
    ShopifyProductSummary,
    ShopifySameCategoryByBrandResponse,
)
from app.services.product_graph_public import (
    _filter_active_similar,
    _is_active_status,
    _summary_from_row,
    _to_slim_bought_together,
    _to_slim_similar,
)
from app.shopify.graph.builder import extract_product_elements


def test_is_active_status_requires_active() -> None:
    assert _is_active_status("active")
    assert _is_active_status("Active")
    assert _is_active_status(" ACTIVE ")
    assert not _is_active_status(None)
    assert not _is_active_status("")
    assert not _is_active_status("draft")
    assert not _is_active_status("archived")


def test_summary_from_row_includes_status() -> None:
    summary = _summary_from_row(
        {
            "id": "9982567285027",
            "title": "Mitsubishi 12,000 BTU",
            "handle": "mitsubishi-12k",
            "status": "active",
        }
    )
    assert summary is not None
    assert summary.status == "active"


def test_slim_similar_includes_status() -> None:
    similar = ShopifySameCategoryByBrandResponse(
        product_id="9852602646819",
        current_vendor="Daikin",
        brands=[
            ShopifyCategoryBrandGroup(
                vendor="Mitsubishi",
                logo=None,
                products=[
                    ShopifyProductSummary(
                        id="9982567285027",
                        title="Mitsubishi 12k",
                        handle="mitsubishi-12k",
                        status="active",
                    )
                ],
            )
        ],
    )
    slim = _to_slim_similar(similar)
    assert slim.brands[0].products[0].status == "active"
    assert slim.brands[0].products[0].id == "9982567285027"


def test_slim_similar_drops_archived_products() -> None:
    similar = ShopifySameCategoryByBrandResponse(
        product_id="9847503094051",
        current_vendor="Goodman",
        brands=[
            ShopifyCategoryBrandGroup(
                vendor="Goodman",
                logo=None,
                products=[
                    ShopifyProductSummary(
                        id="9847503094051",
                        title="Active package",
                        handle="active-package",
                        status="active",
                    ),
                    ShopifyProductSummary(
                        id="8326532694307",
                        title="Archived package",
                        handle="archived-package",
                        status="archived",
                    ),
                ],
            )
        ],
    )
    slim = _to_slim_similar(similar)
    assert len(slim.brands) == 1
    assert len(slim.brands[0].products) == 1
    assert slim.brands[0].products[0].id == "9847503094051"
    assert slim.brands[0].products[0].status == "active"


def test_slim_bought_together_drops_archived_products() -> None:
    items = [
        ShopifyProductRecommendation(
            product=ShopifyProductSummary(
                id="1",
                title="Active accessory",
                handle="active-acc",
                status="active",
            ),
            reason="Compatible: Pad",
        ),
        ShopifyProductRecommendation(
            product=ShopifyProductSummary(
                id="2",
                title="Archived accessory",
                handle="archived-acc",
                status="archived",
            ),
            reason="Compatible: Line set",
        ),
    ]
    refs = _to_slim_bought_together(items)
    assert len(refs) == 1
    assert refs[0].id == "1"
    assert refs[0].status == "active"


def test_filter_active_similar_drops_empty_brands() -> None:
    similar = ShopifySameCategoryByBrandResponse(
        product_id="9847503094051",
        brands=[
            ShopifyCategoryBrandGroup(
                vendor="Goodman",
                products=[
                    ShopifyProductSummary(
                        id="8326532694307",
                        title="Archived only",
                        status="archived",
                    )
                ],
            )
        ],
    )
    filtered = _filter_active_similar(similar)
    assert filtered.brands == []


def test_graph_builder_normalizes_product_status() -> None:
    nodes, _edges = extract_product_elements(
        {
            "id": "1",
            "title": "Draft unit",
            "status": "Draft",
            "handle": "draft-unit",
        }
    )
    product = next(node for node in nodes if node.type == "product")
    assert product.properties["status"] == "draft"
