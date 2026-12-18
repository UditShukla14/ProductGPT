"""Tests for Shopify catalog search and option-set accessory recommendations."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.shopify.catalog import (
    _same_product_category,
    canonical_product_type,
    clear_product_search_cache,
    fold_product_type_tokens,
    get_product_detail,
    product_type_similarity,
    products_bought_together,
    products_same_category,
    products_same_category_by_brand,
    search_products,
)
from app.shopify.storage import upsert_records


@pytest.fixture
def catalog_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.shopify.storage.SHOPIFY_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.shopify.storage._engines", {})
    monkeypatch.setattr("app.shopify.storage._sessions", {})
    clear_product_search_cache()

    upsert_records(
        "products",
        [
            {
                "id": "100",
                "title": "Carrier Condenser 3 Ton 36000 BTU",
                "vendor": "Carrier",
                "product_type": "Condenser",
                "handle": "carrier-condenser-3-ton",
                "tags": ["hvac", "outdoor"],
                "variants": [{"id": "v100", "sku": "COND-3T", "price": "2499.00"}],
                "images": [{"src": "https://example.com/condenser.jpg"}],
            },
            {
                "id": "200",
                "title": "Goodman Coil 3 Ton 36000 BTU",
                "vendor": "Goodman",
                "product_type": "Coil",
                "handle": "goodman-coil-3-ton",
                "variants": [{"id": "v200", "sku": "COIL-3T", "price": "899.00"}],
            },
            {
                "id": "300",
                "title": "Trane Condenser 4 Ton 48000 BTU",
                "vendor": "Trane",
                "product_type": "Condenser",
                "handle": "trane-condenser-4-ton",
                "variants": [{"id": "v300", "sku": "COND-4T", "price": "2899.00"}],
            },
            {
                "id": "400",
                "title": "Goodman Condenser 3 Ton 36000 BTU",
                "vendor": "Goodman",
                "product_type": "Condenser",
                "handle": "goodman-condenser-3-ton",
                "variants": [{"id": "v400", "sku": "GMAN-3T", "price": "2199.00"}],
            },
            {
                "id": "550",
                "title": "Insulated Line Set",
                "vendor": "Goodman",
                "product_type": "Accessory",
                "handle": "line-set",
                "variants": [{"id": "v550", "sku": "LS-30", "price": "2476.00"}],
            },
            {
                "id": "600",
                "title": "80% AFUE Single Stage Gas Furnace",
                "vendor": "Wrangler",
                "product_type": "Gas Furnace",
                "handle": "wrangler-80-afue-single-stage-gas-furnace",
                "variants": [{"id": "v600", "sku": "WRG-80SS", "price": "1400.00"}],
            },
        ],
    )

    upsert_records(
        "option_sets",
        [
            {
                "id": 49,
                "name": "Split A/C Condenser",
                "status": "Active",
                "target_product_ids": ["gid://shopify/Product/100"],
                "elements": [
                    {
                        "label": "Line Sets",
                        "use_in_combination": False,
                        "options": [
                            {
                                "value": "30' Insulated Line Set",
                                "linked_product": {
                                    "product_id": "gid://shopify/Product/550",
                                },
                            }
                        ],
                    }
                ],
                "combinations": [],
            }
        ],
    )

    return tmp_path


def test_search_products_by_title_and_sku(catalog_data):
    by_title = search_products("Carrier", limit=5)
    assert [item["id"] for item in by_title] == ["100"]

    by_sku = search_products("COND-3T", limit=5)
    assert [item["id"] for item in by_sku] == ["100"]


def test_search_products_multiword_brand_and_type(catalog_data):
    """Chat-style queries must match vendor + type tokens, not the whole string."""
    results = search_products("wrangler single stage gas furnace", limit=5)
    assert any(item["id"] == "600" for item in results)
    assert results[0]["vendor"] == "Wrangler"


def test_get_product_detail(catalog_data):
    detail = get_product_detail("100")
    assert detail is not None
    assert detail["title"] == "Carrier Condenser 3 Ton 36000 BTU"
    assert detail["sku"] == "COND-3T"
    assert detail["image_url"] == "https://example.com/condenser.jpg"


def test_products_bought_together(catalog_data):
    items = products_bought_together("100", limit=5)
    assert [item["product"]["id"] for item in items] == ["550"]
    assert items[0]["reason"] == "Compatible: Line Sets"
    assert items[0]["order_count"] is None


def test_products_bought_together_empty_without_option_set(catalog_data):
    assert products_bought_together("300", limit=5) == []


def test_products_same_category(catalog_data):
    items = products_same_category("100", limit=5)
    assert {item["id"] for item in items} == {"400"}


def test_products_same_category_by_brand(catalog_data):
    grouped = products_same_category_by_brand("100", per_brand_limit=5)
    assert grouped["category"] == "Condenser"
    assert grouped["current_vendor"] == "Carrier"
    assert [brand["vendor"] for brand in grouped["brands"]] == ["Goodman"]
    assert [product["id"] for product in grouped["brands"][0]["products"]] == ["400"]


def test_products_same_category_by_brand_filters_btu_and_zone_keywords(catalog_data):
    upsert_records(
        "products",
        [
            {
                "id": "500",
                "title": "Mitsubishi 12,000 BTU Single Zone Mini Split",
                "vendor": "Mitsubishi",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["MSZ-JP12WA"],
                "variants": [{"id": "v500", "sku": "MSZ-JP12WA", "price": "1999.00"}],
            },
            {
                "id": "600",
                "title": "MRCOOL 12,000 BTU Single Zone Mini Split Heat Pump",
                "vendor": "MRCOOL",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DIY-12K"],
                "variants": [{"id": "v600", "sku": "DIY-12K", "price": "1499.00"}],
            },
            {
                "id": "700",
                "title": "MRCOOL 18,000 BTU Single Zone Mini Split Heat Pump",
                "vendor": "MRCOOL",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DIY-18K"],
                "variants": [{"id": "v700", "sku": "DIY-18K", "price": "1699.00"}],
            },
            {
                "id": "800",
                "title": "MRCOOL 12,000 BTU 2 Zone Mini Split Heat Pump",
                "vendor": "MRCOOL",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DIY-12K-2Z"],
                "variants": [{"id": "v800", "sku": "DIY-12K-2Z", "price": "1799.00"}],
            },
        ],
    )

    grouped = products_same_category_by_brand("500", per_brand_limit=5)
    assert grouped["category"] == "Mini Split Heat Pump System"
    assert "BTU: 12,000 BTU" in grouped["match_keywords"]
    assert "Zone: Single zone" in grouped["match_keywords"]
    assert "Type: Mini-split system" in grouped["match_keywords"]
    assert grouped["current_vendor"] == "Mitsubishi"
    assert [brand["vendor"] for brand in grouped["brands"]] == ["MRCOOL"]
    assert [product["id"] for product in grouped["brands"][0]["products"]] == ["600"]


def test_related_products_require_similar_profile_not_btu_keyword_only(catalog_data):
    """Nearly-same mini-splits match; PTACs / wrong capacity / components do not."""
    upsert_records(
        "products",
        [
            {
                "id": "910",
                "title": "Pioneer 12,000 BTU 17 SEER2 Ductless Mini-Split Heat Pump 115V",
                "vendor": "Pioneer",
                "product_type": "Mini-Split Inverter AC Heat Pump System",
                "description": "R-32 inverter heat pump full set",
                "tags": ["WYT012"],
                "variants": [{"id": "v910", "sku": "WYT012", "price": "809.00"}],
            },
            {
                "id": "920",
                "title": "MRCOOL 12,000 BTU 17 SEER2 Mini Split Heat Pump System 115V",
                "vendor": "MRCOOL",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DIY-12"],
                "variants": [{"id": "v920", "sku": "DIY-12", "price": "1199.00"}],
            },
            {
                "id": "925",
                "title": "Daikin 12,000 BTU Mini Split Heat Pump System",
                "vendor": "Daikin",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DX12"],
                "variants": [{"id": "v925", "sku": "DX12", "price": "1399.00"}],
            },
            {
                "id": "930",
                "title": "GE 12,000 BTU PTAC Heat Pump",
                "vendor": "GE",
                "product_type": "PTAC",
                "tags": ["AZVS12"],
                "variants": [{"id": "v930", "sku": "AZVS12", "price": "999.00"}],
            },
            {
                "id": "935",
                "title": "MRCOOL 12,000 BTU Mini Split Condenser Only",
                "vendor": "MRCOOL",
                "product_type": "Mini Split Condenser",
                "tags": ["DIY-12-C"],
                "variants": [{"id": "v935", "sku": "DIY-12-C", "price": "799.00"}],
            },
            {
                "id": "940",
                "title": "Pioneer 18,000 BTU Mini-Split Inverter Heat Pump System",
                "vendor": "Pioneer",
                "product_type": "Mini-Split Inverter AC Heat Pump System",
                "tags": ["WYT018"],
                "variants": [{"id": "v940", "sku": "WYT018", "price": "1499.00"}],
            },
            {
                "id": "950",
                "title": "Daikin 24,000 BTU Mini Split Heat Pump",
                "vendor": "Daikin",
                "product_type": "Mini Split Heat Pump System",
                "tags": ["DX24"],
                "variants": [{"id": "v950", "sku": "DX24", "price": "1899.00"}],
            },
        ],
    )

    grouped = products_same_category_by_brand("910", per_brand_limit=5)
    assert grouped["match_keywords"][0] == "BTU: 12,000 BTU"
    assert "SEER2: 17" in grouped["match_keywords"]
    assert "Voltage: 115V" in grouped["match_keywords"]
    assert grouped["current_vendor"] == "Pioneer"
    brands = {brand["vendor"]: [p["id"] for p in brand["products"]] for brand in grouped["brands"]}
    assert brands == {"Daikin": ["925"], "MRCOOL": ["920"]}


def test_products_same_category_includes_same_vendor_siblings(catalog_data):
    upsert_records(
        "products",
        [
            {
                "id": "10312651899171",
                "title": "Café 1.5 Cu. Ft. Smart Countertop Convection/Microwave Oven",
                "vendor": "Cafe",
                "product_type": "Microwave",
                "handle": "cafe-ccwk15c1wss",
                "status": "active",
                "tags": ["Stainless Steel"],
                "variants": [{"id": "vss", "sku": "CCWK15C1WSS", "price": "1019.00"}],
            },
            {
                "id": "10312651866403",
                "title": "Café 1.5 Cu. Ft. Smart Countertop Convection/Microwave Oven",
                "vendor": "Cafe",
                "product_type": "Microwave",
                "handle": "cafe-ccwk15c1wds",
                "status": "active",
                "tags": ["Matte Black"],
                "variants": [{"id": "vds", "sku": "CCWK15C1WDS", "price": "1119.00"}],
            },
            {
                "id": "ge-micro",
                "title": "GE 1.5 Cu. Ft. Countertop Microwave Oven",
                "vendor": "GE",
                "product_type": "Microwave",
                "handle": "ge-microwave",
                "status": "active",
                "variants": [{"id": "vge", "sku": "GE-MWO", "price": "399.00"}],
            },
        ],
    )

    grouped = products_same_category_by_brand("10312651899171", per_brand_limit=5)
    assert grouped["current_vendor"] == "Cafe"
    assert grouped["category"] == "Microwave"
    assert [brand["vendor"] for brand in grouped["brands"]][0] == "Cafe"
    brands = {
        brand["vendor"]: [product["id"] for product in brand["products"]]
        for brand in grouped["brands"]
    }
    assert brands["Cafe"] == ["10312651866403"]
    assert brands["GE"] == ["ge-micro"]


def test_products_same_category_includes_same_vendor_hvac_siblings(catalog_data):
    upsert_records(
        "products",
        [
            {
                "id": "101",
                "title": "Carrier Condenser 3 Ton 36000 BTU Performance",
                "vendor": "Carrier",
                "product_type": "Condenser",
                "handle": "carrier-condenser-3-ton-performance",
                "variants": [{"id": "v101", "sku": "COND-3T-P", "price": "2599.00"}],
            }
        ],
    )

    grouped = products_same_category_by_brand("100", per_brand_limit=5)
    assert [brand["vendor"] for brand in grouped["brands"]][0] == "Carrier"
    brands = {
        brand["vendor"]: [product["id"] for product in brand["products"]]
        for brand in grouped["brands"]
    }
    assert brands["Carrier"] == ["101"]
    assert brands["Goodman"] == ["400"]


def test_product_type_folding_is_format_agnostic():
    """Hyphens, casing, and hyper-heat wording fold to the same category family."""
    hyper = "Multi position Hyper Heat Pump"
    hyper_alt = "Multi-Position Air Handler Hyper Heat"
    standard = "Multi-Position Air Handler Heat Pump"
    indoor = "Multi-Position Air Handler Indoor Unit"
    heater = "Multi-Position Electric Heater Kits"
    mini_a = "Mini Split Heat Pump System"
    mini_b = "Mini-Split Inverter AC Heat Pump System"

    assert "pump" not in fold_product_type_tokens(hyper)
    assert product_type_similarity(hyper, hyper_alt) >= 0.5
    assert _same_product_category(hyper, hyper_alt)
    assert _same_product_category(hyper, standard)
    assert not _same_product_category(hyper, indoor)
    assert not _same_product_category(hyper, heater)
    assert _same_product_category(mini_a, mini_b)
    assert canonical_product_type(hyper) == canonical_product_type(
        "MULTI-POSITION  hyper   heat  pump"
    )


def test_multi_position_hyper_heat_includes_capacity_variants_and_same_btu_cousins(
    catalog_data,
):
    """SVZ hyper-heat lines: other tonnages + same-BTU standard AH systems related."""
    upsert_records(
        "products",
        [
            {
                "id": "9993701523747",
                "title": (
                    "Mitsubishi SVZ-AP36NL SUZ-AK36NLHZ 36,000 BTU 15.2 SEER2 "
                    "Multi-Position Air Handler Hyper Heating Heat Pump System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi position Hyper Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap36nl-suz-ak36nlhz",
                "tags": ["MSS", "SVZ-AP36NL SUZ-AK36NLHZ"],
                "variants": [
                    {"id": "v36h", "sku": "SVZ-AP36NL SUZ-AK36NLHZ", "price": "5000.00"}
                ],
            },
            {
                "id": "9993703719203",
                "title": (
                    "Mitsubishi SVZ-AP48NL SUZ-AK48NLHZ 48,000 BTU 18.1 SEER2 "
                    "Multi-Position Ducted Air Handler Hyper-Heating H2i System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi position Hyper Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap48nl-suz-ak48nlhz",
                "tags": ["MSS", "SVZ-AP48NL SUZ-AK48NLHZ"],
                "variants": [
                    {"id": "v48h", "sku": "SVZ-AP48NL SUZ-AK48NLHZ", "price": "6000.00"}
                ],
            },
            {
                "id": "9993699393827",
                "title": (
                    "Mitsubishi SVZ-AP30NL SUZ-AK30NLHZ 30,000 BTU 17.1 SEER2 "
                    "Multi-Position Air Handler Hyper Heating Heat Pump System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi position Hyper Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap30nl-suz-ak30nlhz",
                "tags": ["MSS", "SVZ-AP30NL SUZ-AK30NLHZ"],
                "variants": [
                    {"id": "v30h", "sku": "SVZ-AP30NL SUZ-AK30NLHZ", "price": "4500.00"}
                ],
            },
            {
                # Intentionally different Shopify product_type spelling than the 36k.
                "id": "9993696608547",
                "title": (
                    "Mitsubishi SVZ-AP24NL SUZ-AK24NLHZ 24,000 BTU 18.6 SEER2 "
                    "Multi-Position Air Handler Hyper Heating Heat Pump System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi-Position Air Handler Hyper Heat",
                "status": "active",
                "handle": "mitsubishi-svz-ap24nl-suz-ak24nlhz",
                "tags": ["MSS", "SVZ-AP24NL SUZ-AK24NLHZ"],
                "variants": [
                    {"id": "v24h", "sku": "SVZ-AP24NL SUZ-AK24NLHZ", "price": "4000.00"}
                ],
            },
            {
                "id": "9993678848291",
                "title": (
                    "Mitsubishi SVZ-AP18NL SUZ-AA18NLHZ 18,000 BTU 16.2 SEER2 "
                    "Hyper-Heat Multi-Position Air Handler System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi position Hyper Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap18nl-suz-aa18nlhz",
                "tags": ["MSS", "SVZ-AP18NL SUZ-AA18NLHZ"],
                "variants": [
                    {"id": "v18h", "sku": "SVZ-AP18NL SUZ-AA18NLHZ", "price": "3500.00"}
                ],
            },
            {
                "id": "9993674948899",
                "title": (
                    "Mitsubishi SVZ-AP12NL SUZ-AA12NLHZ 12,000 BTU 16.1 SEER2 "
                    "Multi Position Air Handler Hyper Heating Heat Pump System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi position Hyper Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap12nl-suz-aa12nlhz",
                "tags": ["MSS", "SVZ-AP12NL SUZ-AA12NLHZ"],
                "variants": [
                    {"id": "v12h", "sku": "SVZ-AP12NL SUZ-AA12NLHZ", "price": "3000.00"}
                ],
            },
            {
                "id": "9992668283171",
                "title": (
                    "Mitsubishi SVZ-AP36NL SUZ-AA36NL 36,000 BTU 15.8 SEER2 "
                    "Multi-Position Air Handler Heat Pump System - R454B"
                ),
                "vendor": "Mitsubishi",
                "product_type": "Multi-Position Air Handler Heat Pump",
                "status": "active",
                "handle": "mitsubishi-svz-ap36nl-suz-aa36nl",
                "tags": ["SVZ-AP36NL SUZ-AA36NL"],
                "variants": [
                    {"id": "v36s", "sku": "SVZ-AP36NL SUZ-AA36NL", "price": "4800.00"}
                ],
            },
            {
                "id": "indoor-only",
                "title": "Mitsubishi SVZ-AP36NL 36,000 BTU Multi-Position Air Handler Indoor Unit",
                "vendor": "Mitsubishi",
                "product_type": "Multi-Position Air Handler Indoor Unit",
                "status": "active",
                "handle": "mitsubishi-svz-ap36nl-indoor",
                "variants": [{"id": "vi", "sku": "SVZ-AP36NL", "price": "2000.00"}],
            },
        ],
    )

    grouped = products_same_category_by_brand("9993701523747", per_brand_limit=8)
    assert "Type: Multi-position system" in grouped["match_keywords"]
    assert grouped["current_vendor"] == "Mitsubishi"
    brands = {
        brand["vendor"]: [product["id"] for product in brand["products"]]
        for brand in grouped["brands"]
    }
    mitsubishi = brands["Mitsubishi"]
    # Same-BTU cousin ranks first; capacity variants of the hyper-heat line follow.
    assert mitsubishi[0] == "9992668283171"
    assert set(mitsubishi) >= {
        "9992668283171",
        "9993703719203",
        "9993699393827",
        "9993696608547",
        "9993678848291",
        "9993674948899",
    }
    assert "indoor-only" not in mitsubishi
