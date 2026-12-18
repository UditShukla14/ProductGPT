"""Tests for option-set accessory extraction and bought-together replacement."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.shopify.catalog import products_bought_together
from app.shopify.option_sets import (
    accessories_for_product,
    extract_accessory_edges,
    normalize_product_id,
)
from app.shopify.storage import upsert_records


@pytest.fixture
def option_set_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.shopify.storage.SHOPIFY_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.shopify.storage._engines", {})
    monkeypatch.setattr("app.shopify.storage._sessions", {})

    upsert_records(
        "products",
        [
            {
                "id": "100",
                "title": "Host Condenser 3 Ton",
                "vendor": "Goodman",
                "product_type": "Condenser",
                "handle": "host-condenser",
                "variants": [{"id": "v100", "sku": "HOST-3T", "price": "2499.00"}],
            },
            {
                "id": "200",
                "title": "30ft Line Set",
                "vendor": "Goodman",
                "product_type": "Accessory",
                "handle": "line-set-30",
                "variants": [{"id": "v200", "sku": "LS-30", "price": "2476.00"}],
            },
            {
                "id": "300",
                "title": "Roof Curb",
                "vendor": "Daikin",
                "product_type": "Accessory",
                "handle": "roof-curb",
                "variants": [{"id": "v300", "sku": "CURB-14", "price": "1003.20"}],
            },
        ],
    )

    upsert_records(
        "option_sets",
        [
            {
                "id": 47,
                "uuid": "100047",
                "name": "DHC Commercial Units",
                "status": "Active",
                "target_product_ids": [
                    "gid://shopify/Product/100",
                ],
                "elements": [
                    {
                        "id": 99,
                        "type": "dropdown",
                        "label": "Tonnage",
                        "use_in_combination": True,
                        "options": [{"id": 1, "value": "3.0 Ton", "linked_product": None}],
                    },
                    {
                        "id": 104,
                        "type": "checkbox",
                        "label": "Curb",
                        "use_in_combination": False,
                        "options": [
                            {
                                "id": 310,
                                "value": '14" Roof Curb',
                                "linked_product": {
                                    "product_id": "gid://shopify/Product/300",
                                    "product_title": "Roof Curb",
                                },
                            }
                        ],
                    },
                ],
                "combinations": [],
            },
            {
                "id": 42,
                "name": "HVAC Draft",
                "status": "Draft",
                "target_product_ids": ["gid://shopify/Product/100"],
                "elements": [
                    {
                        "label": "Line Sets",
                        "use_in_combination": False,
                        "options": [
                            {
                                "value": "30' Line Set",
                                "linked_product": {
                                    "product_id": "gid://shopify/Product/200",
                                },
                            }
                        ],
                    }
                ],
            },
        ],
    )
    return tmp_path


def test_normalize_product_id_from_gid():
    assert normalize_product_id("gid://shopify/Product/9806568620323") == "9806568620323"
    assert normalize_product_id("100") == "100"
    assert normalize_product_id("product:100") == "100"


def test_extract_accessory_edges_skips_draft_and_maps_hosts(option_set_data):
    from app.shopify.storage import load_all_records

    active = next(s for s in load_all_records("option_sets") if str(s["id"]) == "47")
    edges = extract_accessory_edges(active)
    assert len(edges) == 1
    assert edges[0].host_product_id == "100"
    assert edges[0].accessory_product_id == "300"
    assert edges[0].element_label == "Curb"

    draft = next(s for s in load_all_records("option_sets") if str(s["id"]) == "42")
    assert extract_accessory_edges(draft) == []


def test_products_bought_together_uses_option_sets(option_set_data):
    items = products_bought_together("100", limit=5)
    assert [item["product"]["id"] for item in items] == ["300"]
    assert items[0]["reason"] == "Compatible: Curb"
    assert items[0]["order_count"] is None


def test_accessories_for_product_limit(option_set_data):
    edges = accessories_for_product("100", limit=1)
    assert len(edges) == 1
    assert edges[0].accessory_product_id == "300"
