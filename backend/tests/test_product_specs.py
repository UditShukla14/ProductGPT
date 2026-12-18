"""Tests for Shopify metafield → typed HVAC product specs."""

from __future__ import annotations

from app.shopify.graph.builder import extract_product_elements
from app.shopify.product_specs import compact_specs_for_chat, extract_product_specs


FURNACE_DETAIL = {
    "id": "9619508199715",
    "shopify_id": "gid://shopify/Product/9619508199715",
    "title": "Goodman 80% AFUE Gas Furnace Nine Speed ECM, Single Stage, GR9S800603AN",
    "handle": "goodman-80-afue-gas-furnace-nine-speed-ecm-single-stage-gr9s800603an",
    "vendor": "Goodman",
    "product_type": "Gas Furnace",
    "status": "active",
    "tags": ["60000 BTU", "Gas Furnace", "GR9S800603AN"],
    "description": "The Goodman GR9S800603AN Gas Furnace...",
    "images": [
        {
            "url": "https://cdn.shopify.com/example.png",
            "alt_text": "Furnace",
        }
    ],
    "variants": [
        {
            "id": "49870803796259",
            "sku": "GR9S800603AN",
            "title": "Default Title",
            "price": "1221.00",
            "inventory_quantity": 10,
            "available_for_sale": True,
        }
    ],
    "metafields": [
        {"namespace": "custom", "key": "ahri_no", "value": "GR9S800603AN"},
        {"namespace": "custom", "key": "function_category", "value": "Gas Furnace"},
        {"namespace": "custom", "key": "furnace_efficiency_afue_", "value": "80%"},
        {"namespace": "custom", "key": "refrigerant_type", "value": "R-32"},
        {"namespace": "custom", "key": "total_outdoor_unit_s_btu", "value": "60000"},
        {"namespace": "custom", "key": "voltage_requirements", "value": "110V/120 V"},
        {"namespace": "custom", "key": "motor_speed_type", "value": "Nine Speed ECM"},
        {"namespace": "custom", "key": "min_circuit_amps", "value": "8.7 A"},
        {"namespace": "custom", "key": "max_overcurrent_protection", "value": "15 A"},
        {"namespace": "custom", "key": "dimensions_unit_width_", "value": "14 in"},
        {"namespace": "custom", "key": "dimensions_unit_height_", "value": "33-3/8 in"},
        {"namespace": "custom", "key": "dimensions_unit_depth_", "value": "28 in"},
        {"namespace": "Goodman", "key": "airflow_direction", "value": "Upflow"},
        {"namespace": "Goodman", "key": "btu_furnace", "value": "60,000 BTU's"},
        {"namespace": "goodman", "key": "burner_stages", "value": "Single Stage"},
        {
            "namespace": "global",
            "key": "description_tag",
            "value": "Buy the Goodman GR9S800603AN 80% AFUE Gas Furnace.",
        },
        {
            "namespace": "reviews",
            "key": "rating",
            "value": '{"scale_min":"1.0","scale_max":"5.0","value":"4.29"}',
        },
        {"namespace": "reviews", "key": "rating_count", "value": "1130"},
        {
            "namespace": "judgeme",
            "key": "widget",
            "value": "<div class='jdgm-rev-widg'>huge html</div>",
        },
        {"namespace": "mm-google-shopping", "key": "gender", "value": "Unisex"},
    ],
    "options": [{"name": "Title", "values": ["Default Title"]}],
    "created_at": "2024-09-26T18:41:13Z",
    "updated_at": "2026-07-20T14:06:17Z",
}


def test_extract_furnace_specs_drops_spurious_refrigerant_and_noise():
    specs = extract_product_specs(FURNACE_DETAIL)

    assert specs["btu"] == 60000
    assert specs["afue"] == 80
    assert specs["model"] == "GR9S800603AN"
    assert specs["function_category"] == "Gas Furnace"
    assert specs["stages"] == "Single Stage"
    assert specs["motor_type"] == "Nine Speed ECM"
    assert specs["airflow"] == "Upflow"
    assert specs["voltage"] == 110
    assert specs["min_circuit_amps"] == "8.7 A"
    assert specs["width"] == "14 in"
    assert specs["rating"] == 4.29
    assert specs["rating_count"] == 1130
    assert "refrigerant" not in specs
    assert "judgeme" not in str(specs).lower()


def test_refrigerant_kept_for_cooling_equipment():
    product = {
        "title": "Goodman 3 Ton Condenser",
        "product_type": "Condenser",
        "metafields": [
            {"namespace": "custom", "key": "refrigerant_type", "value": "R-32"},
            {"namespace": "custom", "key": "total_outdoor_unit_s_btu", "value": "36000"},
        ],
    }
    specs = extract_product_specs(product)
    assert specs["refrigerant"] == "r32"
    assert specs["btu"] == 36000


def test_compact_specs_for_chat_omits_seo_copy():
    specs = extract_product_specs(FURNACE_DETAIL)
    chat = compact_specs_for_chat(specs)
    assert "seo_description" not in chat
    assert chat["btu"] == 60000
    assert chat["afue"] == 80


def test_graph_product_node_gets_typed_specs():
    nodes, _edges = extract_product_elements(FURNACE_DETAIL)
    product_node = next(node for node in nodes if node.type == "product")
    props = product_node.properties

    assert props["btu"] == 60000
    assert props["afue"] == 80
    assert props["stages"] == "Single Stage"
    assert props["model"] == "GR9S800603AN"
    assert "refrigerant" not in props
    assert props["title"].startswith("Goodman 80%")
