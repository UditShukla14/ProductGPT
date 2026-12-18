"""Unit tests for chat pricing guard, payload sanitization, and request schema."""

from app.schemas.chat import ChatMessageRequest
from app.services.chat.pricing_guard import PRICING_REFUSAL, is_pricing_intent
from app.services.chat.prompts import (
    GENERAL_SYSTEM_PROMPT,
    PUBLIC_SYSTEM_PROMPT,
    product_scoped_system_prompt,
    resolve_system_prompt,
)
from app.services.chat.sanitize import sanitize_for_chat
from app.services.chat.tools import CHAT_TOOLS, PRODUCT_SCOPED_TOOLS, run_tool


def test_general_prompt_is_multi_brand() -> None:
    assert "multi-brand" in GENERAL_SYSTEM_PROMPT.lower()
    assert "Wrangler" in GENERAL_SYSTEM_PROMPT
    assert "NEVER say you do not carry a brand" in GENERAL_SYSTEM_PROMPT
    assert "graph_product_neighborhood" in GENERAL_SYSTEM_PROMPT
    assert "graph_search_by_specs" in GENERAL_SYSTEM_PROMPT
    assert "NEVER say you lack warranty tools" in GENERAL_SYSTEM_PROMPT
    assert "burner count" in GENERAL_SYSTEM_PROMPT.lower()
    assert "Would you like to add or change anything?" in GENERAL_SYSTEM_PROMPT
    assert "forbidden" in GENERAL_SYSTEM_PROMPT.lower()


def test_public_prompt_is_ollie_not_a_spec_form() -> None:
    assert "Ollie" in PUBLIC_SYSTEM_PROMPT
    assert "WorxStream" in PUBLIC_SYSTEM_PROMPT
    assert "Would you like to add or change anything?" in PUBLIC_SYSTEM_PROMPT
    assert "forbidden" in PUBLIC_SYSTEM_PROMPT.lower()
    assert "shopify_product_context" in PUBLIC_SYSTEM_PROMPT
    assert "numbered list" in PUBLIC_SYSTEM_PROMPT.lower()
    assert "I found a few options" in PUBLIC_SYSTEM_PROMPT
    assert "Did I miss anything?" in PUBLIC_SYSTEM_PROMPT


def test_resolve_system_prompt_uses_public_ollie() -> None:
    general = resolve_system_prompt(source="internal")
    public = resolve_system_prompt(source="public")
    assert general.startswith("You are ProductGPT")
    assert public.startswith("You are Ollie")
    scoped = resolve_system_prompt(
        source="public",
        product_id="1",
        title="Unit",
        sku="SKU",
        vendor="Daikin",
        product_type="Mini Split",
    )
    assert "Ollie" in scoped
    assert "product_id: 1" in scoped


def test_product_scoped_prompt_allows_alternatives() -> None:
    prompt = product_scoped_system_prompt(
        product_id="1",
        title="Goodman Furnace",
        sku="GR9S",
        vendor="Goodman",
        product_type="Gas Furnace",
    )
    assert "similar_products" in prompt
    assert "public_recommendations" in prompt
    assert "search_shopify_products" in prompt
    assert "MUST call search_shopify_products" in prompt
    assert "graph_product_neighborhood" in prompt
    assert "graph_search_by_specs" in prompt
    assert "NEVER say you do not have warranty tools" in prompt


def test_product_scoped_tools_include_catalog_search_and_graph() -> None:
    names = {tool["name"] for tool in PRODUCT_SCOPED_TOOLS}
    assert "get_selected_product_context" in names
    assert "search_shopify_products" in names
    assert "graph_product_neighborhood" in names
    assert "graph_accessories" in names
    assert "graph_similar_by_brand" in names
    assert "graph_matchups" in names
    assert "graph_search_by_specs" in names
    assert "graph_search_nodes" in names


def test_general_tools_include_graph() -> None:
    names = {tool["name"] for tool in CHAT_TOOLS}
    assert "graph_product_neighborhood" in names
    assert "graph_matchups" in names
    assert "graph_search_by_specs" in names
    assert "graph_search_nodes" in names


def test_run_tool_allows_catalog_search_when_product_scoped() -> None:
    text, preview = run_tool(
        db=None,  # type: ignore[arg-type]
        name="recommend_hvac",
        tool_input={},
        forced_product_id="123",
    )
    assert "not available in product-scoped chat" in text
    assert preview.get("error") == "tool_not_allowed"


def test_chat_request_allows_omitted_product_id() -> None:
    payload = ChatMessageRequest(message="2 ton heat pump SEER2 15")
    assert payload.product_id is None
    assert payload.message.startswith("2 ton")


def test_chat_request_accepts_product_id() -> None:
    payload = ChatMessageRequest(message="What is SEER2?", product_id="12345")
    assert payload.product_id == "12345"


def test_chat_request_rejects_empty_product_id() -> None:
    try:
        ChatMessageRequest(message="hello", product_id="")
        raise AssertionError("expected validation error for empty product_id")
    except Exception:
        pass


def test_pricing_intent_detects_common_phrases() -> None:
    assert is_pricing_intent("How much does this cost?")
    assert is_pricing_intent("What's the price?")
    assert is_pricing_intent("Need a quote for a 2 ton unit")
    assert is_pricing_intent("any discounts available?")
    assert not is_pricing_intent("2 ton heat pump SEER2 15 R-32")
    assert not is_pricing_intent("matchups for GSXN402410")


def test_sanitize_strips_price_fields() -> None:
    cleaned = sanitize_for_chat(
        {
            "title": "Unit",
            "price": "199.00",
            "compare_at_price": "249.00",
            "variants": [{"sku": "ABC", "price": "10", "unit_price": "10"}],
            "raw_json": "{}",
            "all_fields": {"x": "y"},
        }
    )
    assert cleaned["title"] == "Unit"
    assert "price" not in cleaned
    assert "compare_at_price" not in cleaned
    assert "raw_json" not in cleaned
    assert "all_fields" not in cleaned
    assert cleaned["variants"][0]["sku"] == "ABC"
    assert "price" not in cleaned["variants"][0]
    assert "unit_price" not in cleaned["variants"][0]
    assert "pricing" in PRICING_REFUSAL.lower()


if __name__ == "__main__":
    test_chat_request_allows_omitted_product_id()
    test_chat_request_accepts_product_id()
    test_chat_request_rejects_empty_product_id()
    test_pricing_intent_detects_common_phrases()
    test_sanitize_strips_price_fields()
    print("ok")
