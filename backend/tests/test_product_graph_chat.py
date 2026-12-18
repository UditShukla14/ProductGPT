"""Unit tests for typed ProductGraph chat helpers and tool wiring."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.schemas.shopify_catalog import (
    ShopifyCategoryBrandGroup,
    ShopifyProductRecommendation,
    ShopifyProductSummary,
    ShopifyPublicMatchups,
    ShopifyPublicProductRef,
    ShopifySameCategoryByBrandResponse,
)
from app.services.chat.tools import (
    CHAT_TOOLS,
    GRAPH_CHAT_TOOLS,
    PRODUCT_SCOPED_TOOLS,
    run_tool,
)
from app.services import product_graph_chat as graph_chat


def test_graph_tools_registered_on_both_surfaces() -> None:
    graph_names = {tool["name"] for tool in GRAPH_CHAT_TOOLS}
    assert graph_names == {
        "graph_product_neighborhood",
        "graph_accessories",
        "graph_similar_by_brand",
        "graph_matchups",
        "graph_search_nodes",
        "graph_search_by_specs",
    }
    chat_names = {tool["name"] for tool in CHAT_TOOLS}
    scoped_names = {tool["name"] for tool in PRODUCT_SCOPED_TOOLS}
    assert graph_names <= chat_names
    assert graph_names <= scoped_names


def test_run_tool_allows_graph_tools_when_product_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_neighborhood(product_id: str) -> dict[str, Any]:
        captured["product_id"] = product_id
        return {
            "product": {
                "id": product_id,
                "title": "Unit",
                "specs": {"warranty_parts": "10 YEARS"},
            },
            "brand": None,
            "variant_skus": [],
            "components": [],
            "faq": [],
            "notes": "",
        }

    monkeypatch.setattr(graph_chat, "fetch_product_neighborhood", _fake_neighborhood)
    monkeypatch.setattr(
        "app.services.chat.tools.fetch_product_neighborhood",
        _fake_neighborhood,
    )

    text, preview = run_tool(
        db=None,  # type: ignore[arg-type]
        name="graph_product_neighborhood",
        tool_input={"product_id": "10683"},
        forced_product_id="999",
    )
    assert preview.get("error") != "tool_not_allowed"
    assert captured["product_id"] == "10683"
    payload = json.loads(text)
    assert payload["product"]["id"] == "10683"
    assert payload["product"]["specs"]["warranty_parts"] == "10 YEARS"


def test_run_tool_does_not_overwrite_graph_product_id(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_accessories(product_id: str) -> dict[str, Any]:
        captured["product_id"] = product_id
        return {"product_id": product_id, "count": 0, "items": []}

    monkeypatch.setattr(
        "app.services.chat.tools.fetch_graph_accessories",
        _fake_accessories,
    )

    _, preview = run_tool(
        db=None,  # type: ignore[arg-type]
        name="graph_accessories",
        tool_input={"product_id": "10683"},
        forced_product_id="selected-only",
    )
    assert preview.get("error") != "tool_not_allowed"
    assert captured["product_id"] == "10683"


def test_props_to_specs_includes_warranty() -> None:
    specs = graph_chat._props_to_specs(
        {
            "btu": 36000,
            "warranty_parts": "ALL PARTS - 10 YEARS PARTS",
            "warranty_unit": "10 YEARS UNIT REPLACEMENT",
            "seo_description": "ignored marketing",
            "price": "should-not-matter",
        }
    )
    assert specs["btu"] == 36000
    assert specs["warranty_parts"] == "ALL PARTS - 10 YEARS PARTS"
    assert specs["warranty_unit"] == "10 YEARS UNIT REPLACEMENT"
    assert "seo_description" not in specs
    assert "price" not in specs


def test_parse_faq_content_limits() -> None:
    items = [{"question": f"Q{i}", "answer": f"A{i}"} for i in range(12)]
    parsed = graph_chat._parse_faq_content(json.dumps(items))
    assert len(parsed) == 8
    assert parsed[0]["question"] == "Q0"


def test_fetch_product_neighborhood_shapes_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResult:
        def single(self) -> dict[str, Any]:
            return {
                "props": {
                    "shopify_id": "10683",
                    "handle": "goodman-gpgm36012031",
                    "title": "Goodman Package Unit",
                    "vendor": "Goodman",
                    "product_type": "Package Unit",
                    "status": "active",
                    "btu": 60000,
                    "warranty_parts": "ALL PARTS - 10 YEARS PARTS",
                },
                "brand_name": "Goodman",
                "brand_logo": "https://example.com/goodman.png",
                "variant_skus": ["GPGM36012031"],
                "components": [{"type": "outdoor", "model": "GPGM36012031"}],
                "faq_content": json.dumps(
                    [{"question": "What SEER2?", "answer": "13.4"}]
                ),
                "notes": "Package notes",
            }

    class _FakeSession:
        def run(self, *_args: Any, **_kwargs: Any) -> _FakeResult:
            return _FakeResult()

        def __enter__(self) -> _FakeSession:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr(graph_chat, "_ensure_graph", lambda: None)
    monkeypatch.setattr(
        graph_chat.neo4j_client,
        "session",
        lambda: _FakeSession(),
    )

    payload = graph_chat.fetch_product_neighborhood("10683")
    assert "error" not in payload
    assert payload["product"]["id"] == "10683"
    assert payload["product"]["sku"] == "GPGM36012031"
    assert payload["product"]["specs"]["warranty_parts"] == "ALL PARTS - 10 YEARS PARTS"
    assert payload["brand"]["name"] == "Goodman"
    assert payload["faq"][0]["question"] == "What SEER2?"
    assert payload["notes"] == "Package notes"
    assert payload["components"][0]["type"] == "outdoor"


def test_fetch_graph_accessories_maps_recommendations(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = ShopifyProductSummary(
        id="550",
        title="Line Set",
        vendor="Goodman",
        product_type="Accessory",
        sku="LS-30",
        handle="line-set",
        status="active",
    )
    monkeypatch.setattr(graph_chat, "_ensure_graph", lambda: None)
    monkeypatch.setattr(
        graph_chat,
        "get_accessories_graph",
        lambda _pid: [
            ShopifyProductRecommendation(
                product=summary,
                order_count=None,
                reason="Compatible: Line Set",
            )
        ],
    )
    payload = graph_chat.fetch_graph_accessories("100")
    assert payload["count"] == 1
    assert payload["items"][0]["id"] == "550"
    assert payload["items"][0]["reason"] == "Compatible: Line Set"


def test_fetch_graph_similar_and_matchups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph_chat, "_ensure_graph", lambda: None)
    monkeypatch.setattr(
        graph_chat,
        "get_similar_products_graph",
        lambda _pid, per_brand=8: ShopifySameCategoryByBrandResponse(
            product_id="100",
            category="Gas Furnace",
            current_vendor="Goodman",
            match_keywords=[],
            brands=[
                ShopifyCategoryBrandGroup(
                    vendor="Wrangler",
                    logo=None,
                    products=[
                        ShopifyProductSummary(
                            id="600",
                            title="Wrangler Furnace",
                            vendor="Wrangler",
                            product_type="Gas Furnace",
                            sku="WRG-80SS",
                            handle="wrangler-furnace",
                            status="active",
                        )
                    ],
                )
            ],
        ),
    )
    monkeypatch.setattr(
        graph_chat,
        "get_product_matchups_graph",
        lambda _pid, limit=25: ShopifyPublicMatchups(
            query="GSXN4",
            similar_matchups=[ShopifyPublicProductRef(id="200", handle="other")],
        ),
    )

    similar = graph_chat.fetch_graph_similar("100", per_brand=8)
    assert similar["brands"][0]["vendor"] == "Wrangler"
    assert similar["brands"][0]["products"][0]["id"] == "600"

    matchups = graph_chat.fetch_graph_matchups("100", limit=10)
    assert matchups["count"] == 1
    assert matchups["similar_matchups"][0]["id"] == "200"


def test_search_products_by_r32_specs_filters_burner_count(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from app.models.engineering_product import EngineeringProduct

    class _FakeQuery:
        def all(self) -> list[EngineeringProduct]:
            rows = [
                {
                    "SKU": "GR9S800603AN",
                    "productClassPim": "Gas Furnace",
                    "noxBurnerType": "Non NOx Rated",
                    "numberOfBurners": "3",
                },
                {
                    "SKU": "GR9S800604BN",
                    "productClassPim": "Gas Furnace",
                    "noxBurnerType": "Non NOx Rated",
                    "numberOfBurners": "3",
                },
                {
                    "SKU": "GR9S800803BX",
                    "productClassPim": "Gas Furnace",
                    "noxBurnerType": "Low NOx",
                    "numberOfBurners": None,
                },
            ]
            products: list[EngineeringProduct] = []
            for row in rows:
                product = EngineeringProduct(
                    sku=row["SKU"],
                    short_description=f"Furnace {row['SKU']}",
                    product_type="Equipment",
                    product_category="Unitary",
                    raw_json=json.dumps(row),
                )
                products.append(product)
            return products

    class _FakeSession:
        def query(self, _model: type) -> _FakeQuery:
            return _FakeQuery()

    monkeypatch.setattr(graph_chat, "_lookup_shopify_by_sku", lambda _sku: None)

    payload = graph_chat.search_products_by_r32_specs(
        _FakeSession(),  # type: ignore[arg-type]
        filters={"number_of_burners": 3, "product_class": "Gas Furnace"},
        limit=10,
    )
    assert payload["count"] == 2
    skus = {item["sku"] for item in payload["items"]}
    assert skus == {"GR9S800603AN", "GR9S800604BN"}
    assert all(item["specs"]["number_of_burners"] == 3 for item in payload["items"])


def test_run_tool_graph_search_by_specs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.chat.tools.search_catalog_by_properties",
        lambda _db, **kwargs: {
            "properties": kwargs.get("properties"),
            "count": 1,
            "items": [{"sku": "GR9S800603AN", "properties": {"number_of_burners": 3}}],
            "sources": ["product_graph", "r32_engineering"],
        },
    )
    text, preview = run_tool(
        db=None,  # type: ignore[arg-type]
        name="graph_search_by_specs",
        tool_input={"properties": {"number_of_burners": 3, "product_class": "Gas Furnace"}},
        forced_product_id="999",
    )
    assert preview.get("error") != "tool_not_allowed"
    assert preview["count"] == 1
    payload = json.loads(text)
    assert payload["items"][0]["sku"] == "GR9S800603AN"


def test_search_graph_nodes_dynamic_property_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResult:
        def data(self) -> list[dict[str, Any]]:
            return [
                {
                    "props": {
                        "id": "furnace:GR9S800603AN",
                        "type": "furnace",
                        "model": "GR9S800603AN",
                        "number_of_burners": 3,
                        "nox_burner": "Non NOx Rated",
                    }
                }
            ]

    class _FakeSession:
        def run(self, *_args: Any, **_kwargs: Any) -> _FakeResult:
            return _FakeResult()

        def __enter__(self) -> _FakeSession:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr(graph_chat, "_ensure_graph", lambda: None)
    monkeypatch.setattr(graph_chat.neo4j_client, "session", lambda: _FakeSession())

    payload = graph_chat.search_graph_nodes(
        node_type="furnace",
        properties={"number_of_burners": 3},
        limit=5,
    )
    assert payload["count"] == 1
    assert payload["items"][0]["node_type"] == "furnace"
    assert payload["items"][0]["properties"]["number_of_burners"] == 3


def test_normalize_property_filters_rejects_invalid_keys() -> None:
    assert graph_chat._normalize_property_filters(
        {"number_of_burners": 3, "bad-key": 1, "also bad": "x"}
    ) == {"number_of_burners": 3}
