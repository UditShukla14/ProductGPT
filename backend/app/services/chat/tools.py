"""Tool definitions and executors for Claude chat retrieval."""

from __future__ import annotations

import json
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.schemas.component_search import ComponentSearchRequest
from app.schemas.recommendations import HvacRecommendationRequest
from app.services.accessories import load_engineering_product_map
from app.services.chat.sanitize import sanitize_for_chat, truncate_json_text
from app.services.component_search import search_by_component
from app.services.recommender import recommend_hvac_systems
from app.services.product_faq import get_product_faq
from app.services.product_notes import get_product_notes
from app.services.product_graph_chat import (
    fetch_graph_accessories,
    fetch_graph_matchups,
    fetch_graph_similar,
    fetch_product_neighborhood,
    search_catalog_by_properties,
    search_graph_nodes,
    search_products_by_r32_specs,
)
from app.services.product_graph_public import (
    ProductGraphUnavailableError,
    get_shopify_recommendations,
    product_graph_is_ready,
    search_products_graph,
)
from app.services.r32_graph_specs import (
    extract_r32_specs_from_product,
    warranty_specs_from_r32,
)
from app.shopify.catalog import (
    get_product_detail,
    products_bought_together,
    search_products,
)
from app.shopify.hvac_matchups import shopify_product_hvac_matchups
from app.shopify.storage import count_records

CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "recommend_hvac",
        "description": (
            "Recommend AHRI-certified Goodman HVAC system matchups using structured "
            "filters (tonnage, SEER2, equipment category, refrigerant, flow, widths). "
            "Goodman ratings only — for other brands use search_shopify_products."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "tonnage": {"type": "number", "description": "System tonnage, e.g. 2 or 2.5"},
                "min_seer": {"type": "number", "description": "Minimum SEER2"},
                "max_seer": {"type": "number", "description": "Maximum SEER2"},
                "equipment_category": {
                    "type": "string",
                    "description": "AC, Heat Pump, Package AC, or Package Heat Pump",
                },
                "refrigerant_type": {
                    "type": "string",
                    "description": "R-32 or R-410A",
                },
                "flow": {
                    "type": "string",
                    "description": "Coil/air-handler orientation: Horizontal or Vertical",
                },
                "coil_width": {"type": "string", "description": "Coil width in inches"},
                "furnace_width": {"type": "string", "description": "Furnace width in inches"},
                "limit": {"type": "integer", "description": "Max results (default 8)"},
                "prefer_higher_seer": {"type": "boolean"},
            },
        },
    },
    {
        "name": "search_hvac_component",
        "description": (
            "Search Goodman AHRI-certified HVAC matchups by outdoor, coil, or furnace "
            "model number. Returns similar AHRI systems and compatible bought-together "
            "parts. For multi-brand Shopify catalog search use search_shopify_products."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Outdoor, coil, or furnace model number",
                },
                "component_type": {
                    "type": "string",
                    "enum": ["outdoor", "coil", "furnace", "auto"],
                },
                "equipment_category": {"type": "string"},
                "refrigerant_type": {"type": "string"},
                "flow": {"type": "string"},
                "coil_width": {"type": "string"},
                "furnace_width": {"type": "string"},
                "limit": {"type": "integer"},
                "prefer_higher_seer": {"type": "boolean"},
            },
            "required": ["model"],
        },
    },
    {
        "name": "search_shopify_products",
        "description": (
            "Search the synced multi-brand Shopify catalog by title, SKU, vendor, or tags "
            "(Goodman, Wrangler, Daikin, Amana, MR COOL, Trane, LG, etc.). After results "
            "return, list every product (title, vendor, handle) in your reply — never "
            "say you found options without naming them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search text (min 2 characters)"},
                "limit": {"type": "integer", "description": "Max products (default 8)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "shopify_product_context",
        "description": (
            "Load a Shopify product by id with specs, notes, FAQ, option-set "
            "accessories, similar products by brand, Goodman AHRI matchups when the "
            "SKU maps, plus public_recommendations (same bought_together / "
            "similar_products / matchups blocks as the public Shopify product API). "
            "Does not include pricing."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "Shopify product id"},
                "matchups_limit": {"type": "integer"},
            },
            "required": ["product_id"],
        },
    },
]

GRAPH_CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "graph_product_neighborhood",
        "description": (
            "Read one ProductGraph product by Shopify id: specs (including warranty_* "
            "from R32/metafields when present), FAQ, notes, brand, variant SKUs, and "
            "linked HVAC components. Use for warranty, specs, FAQ, or notes questions. "
            "Never claim warranty data is unavailable without calling this (or product "
            "context) first. Does not include pricing."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {
                    "type": "string",
                    "description": "Shopify product id (or product:{id})",
                },
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "graph_accessories",
        "description": (
            "Compatible accessories for a product from option-set HAS_ACCESSORY edges "
            "(one per option-set label). Prefer this for accessory-only questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "Shopify product id"},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "graph_similar_by_brand",
        "description": (
            "Same-category alternatives from the ProductGraph (not AHRI), including "
            "the current brand and others. Use for related models, finishes, or other brands."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "Shopify product id"},
                "per_brand": {
                    "type": "integer",
                    "description": "Max products per brand (default 8, max 8)",
                },
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "graph_matchups",
        "description": (
            "Products that share HVAC components via MATCHES_COMPONENT (graph matchups). "
            "Distinct from Goodman AHRI recommend_hvac / search_hvac_component."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "Shopify product id"},
                "limit": {
                    "type": "integer",
                    "description": "Max matchups (default 25, max 25)",
                },
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "graph_search_nodes",
        "description": (
            "Search ProductGraph nodes by node_type and ANY node property. Pass filters "
            "in the properties object (e.g. {number_of_burners: 3, vendor: Goodman}) — "
            "not free-form Cypher. node_type: product, outdoor, coil, furnace, "
            "certification, brand, accessory, category, refrigerant, faq, notes. Omit "
            "node_type to search across those types. Use query for text search on "
            "title/model/sku/vendor/ahri. Returns matching nodes with their properties."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "node_type": {
                    "type": "string",
                    "description": "ProductGraphNode type (optional)",
                },
                "query": {
                    "type": "string",
                    "description": "Optional text search",
                },
                "properties": {
                    "type": "object",
                    "description": "Property filters — any key on the node, e.g. number_of_burners, nox_burner, seer, ahri_number",
                    "additionalProperties": True,
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results (default 20, max 25)",
                },
            },
        },
    },
    {
        "name": "graph_search_by_specs",
        "description": (
            "Search catalog + R32 engineering by ANY product property (merged graph + "
            "R32). Same as graph_search_nodes for products but also finds R32 rows not "
            "yet on Shopify graph. Pass filters in properties, e.g. "
            "{number_of_burners: 3, product_class: Gas Furnace}. REQUIRED for burner "
            "count / NOx / speed discovery questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional text search"},
                "properties": {
                    "type": "object",
                    "description": "Any product/R32 property filters",
                    "additionalProperties": True,
                },
                "number_of_burners": {"type": "integer"},
                "number_of_speeds": {"type": "integer"},
                "nox_burner": {"type": "string"},
                "product_class": {"type": "string"},
                "brand": {"type": "string"},
                "afue": {"type": "integer"},
                "btu": {"type": "integer"},
                "stages": {"type": "string"},
                "motor_type": {"type": "string"},
                "limit": {
                    "type": "integer",
                    "description": "Max results (default 20, max 25)",
                },
            },
        },
    },
]

CHAT_TOOLS.extend(GRAPH_CHAT_TOOLS)

PRODUCT_SCOPED_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_selected_product_context",
        "description": (
            "Load the currently selected Shopify product with specs, notes, FAQ, "
            "option-set accessories, similar products by brand, Goodman AHRI matchups "
            "when available, plus public_recommendations (same blocks as the public "
            "Shopify product API: bought_together, similar_products, matchups). Use "
            "public_recommendations when answering about other brands or alternatives. "
            "Does not include pricing. product_id is fixed by the server."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "matchups_limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "search_shopify_products",
        "description": (
            "REQUIRED when the user asks for another brand or a catalog product "
            "not on the selected item (e.g. Wrangler furnace, Daikin coil). "
            "Searches the multi-brand ProductGraph/Shopify catalog. After results "
            "return, list every product (title, vendor, handle) in your reply. "
            "Never claim a brand is unavailable without calling this tool first."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search text (min 2 characters)"},
                "limit": {"type": "integer", "description": "Max products (default 8)"},
            },
            "required": ["query"],
        },
    },
]
PRODUCT_SCOPED_TOOLS.extend(GRAPH_CHAT_TOOLS)


def _compact_json(payload: Any) -> str:
    cleaned = sanitize_for_chat(payload)
    return truncate_json_text(json.dumps(cleaned, default=str, separators=(",", ":")))


def _summarize_hvac_systems(recommendations: list[Any], *, limit: int = 8) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for rec in recommendations[:limit]:
        system = rec.system
        items.append(
            {
                "ahri_number": system.ahri_number,
                "tonnage": system.tonnage,
                "seer": system.seer,
                "eer": system.eer,
                "hspf": system.hspf,
                "equipment_category": system.equipment_category,
                "refrigerant_type": system.refrigerant_type,
                "indoor_type": system.indoor_type,
                "coil_width": system.coil_width,
                "furnace_width": system.furnace_width,
                "outdoor_model": system.outdoor_model,
                "coil_model": system.coil_model,
                "furnace_model": system.furnace_model,
                "model_status": system.model_status,
                "score": rec.score,
                "reason": rec.reason,
            }
        )
    return items


def execute_recommend_hvac(db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    limit = min(int(tool_input.get("limit") or 8), 10)
    request = HvacRecommendationRequest(
        tonnage=tool_input.get("tonnage"),
        min_seer=tool_input.get("min_seer"),
        max_seer=tool_input.get("max_seer"),
        equipment_category=tool_input.get("equipment_category"),
        refrigerant_type=tool_input.get("refrigerant_type"),
        flow=tool_input.get("flow"),
        coil_width=tool_input.get("coil_width"),
        furnace_width=tool_input.get("furnace_width"),
        limit=limit,
        prefer_higher_seer=bool(tool_input.get("prefer_higher_seer", True)),
    )
    result = recommend_hvac_systems(db, request)
    summary = {
        "recommendations": _summarize_hvac_systems(result.recommendations, limit=limit),
        "meta": {
            "strategy_used": result.meta.get("strategy_used"),
            "candidate_count": result.meta.get("candidate_count"),
            "returned": result.meta.get("returned"),
        },
        "hint": (
            "List these systems in your reply (outdoor/coil/furnace models, tonnage, "
            "SEER2). Do not say you found options without naming them."
            if result.recommendations
            else "No AHRI matchups for these filters. Still search the Shopify catalog."
        ),
    }
    return _compact_json(summary), {
        "tool": "recommend_hvac",
        "count": len(summary["recommendations"]),
        "items": summary["recommendations"],
    }


def execute_search_hvac_component(db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    limit = min(int(tool_input.get("limit") or 8), 10)
    request = ComponentSearchRequest(
        model=str(tool_input["model"]),
        component_type=tool_input.get("component_type") or "auto",
        equipment_category=tool_input.get("equipment_category"),
        refrigerant_type=tool_input.get("refrigerant_type"),
        flow=tool_input.get("flow"),
        coil_width=tool_input.get("coil_width"),
        furnace_width=tool_input.get("furnace_width"),
        limit=limit,
        prefer_higher_seer=bool(tool_input.get("prefer_higher_seer", True)),
    )
    result = search_by_component(db, request)
    summary = {
        "query": result.query,
        "matched_type": result.matched_type,
        "matched_model": result.matched_model,
        "similar_matchups": _summarize_hvac_systems(result.similar_matchups, limit=limit),
        "bought_together": [
            {
                "type": item.type,
                "model": item.model,
                "matchup_count": item.matchup_count,
                "best_seer": item.best_seer,
            }
            for item in result.bought_together[:8]
        ],
        "meta": {
            "total_matchups": result.meta.get("total_matchups"),
            "returned": result.meta.get("returned"),
        },
    }
    return _compact_json(summary), {
        "tool": "search_hvac_component",
        "matched_model": result.matched_model,
        "matched_type": result.matched_type,
        "count": len(summary["similar_matchups"]),
        "items": summary["similar_matchups"],
    }


def execute_search_shopify_products(_db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    query = str(tool_input.get("query") or "").strip()
    if len(query) < 2:
        payload = {"error": "query must be at least 2 characters", "results": []}
        return _compact_json(payload), {"tool": "search_shopify_products", "count": 0, "items": []}

    limit = min(int(tool_input.get("limit") or 8), 15)
    cleaned: list[dict[str, Any]] = []
    source = "sqlite"

    # Prefer ProductGraph fulltext (same path as GET /shopify/products/search).
    if product_graph_is_ready():
        try:
            summaries = search_products_graph(query, limit=limit)
            cleaned = [
                {
                    "id": s.id,
                    "title": s.title,
                    "vendor": s.vendor,
                    "product_type": s.product_type,
                    "sku": s.sku,
                    "status": s.status,
                    "handle": s.handle,
                    "image_url": s.image_url,
                }
                for s in summaries
            ]
            source = "product_graph"
        except ProductGraphUnavailableError:
            cleaned = []

    if not cleaned:
        if count_records("products") == 0 and not cleaned:
            payload = {
                "error": "Shopify products database is empty. Data has not been synced yet.",
                "results": [],
            }
            return _compact_json(payload), {"tool": "search_shopify_products", "count": 0, "items": []}
        products = search_products(query, limit=limit)
        cleaned = [
            {
                "id": p.get("id"),
                "title": p.get("title"),
                "vendor": p.get("vendor"),
                "product_type": p.get("product_type"),
                "sku": p.get("sku"),
                "status": p.get("status"),
                "handle": p.get("handle"),
                "image_url": p.get("image_url"),
            }
            for p in products
        ]
        source = "sqlite"

    summary = {
        "query": query,
        "source": source,
        "results": cleaned,
        "hint": (
            "Reply with a numbered list of these results. Each item: title, vendor, "
            "handle, and sku when present. Do not say you found options without "
            "naming them. Do not ask to add or change details. "
            "If the user later asks for details, call shopify_product_context "
            "(or graph_product_neighborhood) with that product's id."
            if cleaned
            else (
                "No matches for this query. Try a shorter query (e.g. brand + "
                "'furnace' or brand + 'gas furnace') before telling the user "
                "the brand is unavailable."
            )
        ),
    }
    return _compact_json(summary), {
        "tool": "search_shopify_products",
        "count": len(cleaned),
        "items": cleaned,
        "source": source,
    }


def _compatible_accessories_from_recs(result: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for rec in result.bought_together:
        product = rec.product
        handle = str(product.handle or "").strip()
        if not handle:
            continue
        items.append(
            {
                "id": product.id,
                "handle": handle,
                "title": product.title,
                "vendor": product.vendor,
                "sku": product.sku,
                "product_type": product.product_type,
                "category": (rec.reason or "").removeprefix("Compatible: ").strip() or None,
                "reason": rec.reason,
            }
        )
    return items


def _similar_products_from_recs(result: Any, *, per_brand_limit: int = 8) -> dict[str, Any]:
    similar = result.similar_products
    brands: list[dict[str, Any]] = []
    for group in similar.brands:
        products: list[dict[str, Any]] = []
        for product in group.products[:per_brand_limit]:
            handle = str(product.handle or "").strip()
            products.append(
                {
                    "id": product.id,
                    "handle": handle or None,
                    "title": product.title,
                    "vendor": product.vendor,
                    "sku": product.sku,
                    "product_type": product.product_type,
                }
            )
        if products:
            brands.append(
                {
                    "vendor": group.vendor,
                    "logo": group.logo,
                    "products": products,
                }
            )
    return {
        "category": similar.category,
        "current_vendor": similar.current_vendor,
        "match_keywords": list(similar.match_keywords or []),
        "brands": brands,
    }


def _public_matchups_from_recs(result: Any) -> dict[str, Any]:
    """Slim matchups block identical to GET /public/shopify/products/{id}.matchups."""
    matchups = getattr(result, "matchups", None)
    if matchups is None:
        return {"query": "", "similar_matchups": []}
    return {
        "query": matchups.query or "",
        "similar_matchups": [
            {"id": ref.id, "handle": ref.handle}
            for ref in (matchups.similar_matchups or [])
        ],
    }


def _compatible_accessories_for_chat(product_id: str) -> list[dict[str, Any]]:
    """One accessory per option-set category, with product handle for answers."""
    if product_graph_is_ready():
        try:
            return _compatible_accessories_from_recs(
                get_shopify_recommendations(product_id, full=True)
            )
        except (ProductGraphUnavailableError, KeyError):
            pass

    items = []
    for edge in products_bought_together(product_id):
        product = edge.get("product") or {}
        handle = str(product.get("handle") or "").strip()
        if not handle:
            continue
        reason = str(edge.get("reason") or "")
        items.append(
            {
                "id": product.get("id"),
                "handle": handle,
                "title": product.get("title"),
                "vendor": product.get("vendor"),
                "sku": product.get("sku"),
                "product_type": product.get("product_type"),
                "category": reason.removeprefix("Compatible: ").strip() or None,
                "reason": reason or None,
            }
        )
    return items


def _graph_recs_for_chat(
    product_id: str,
    *,
    similar_products_per_brand: int = 8,
    matchups_limit: int = 25,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Fetch option-set accessories, similar brands, and public matchups once."""
    empty_similar: dict[str, Any] = {
        "category": None,
        "current_vendor": None,
        "match_keywords": [],
        "brands": [],
    }
    empty_matchups: dict[str, Any] = {"query": "", "similar_matchups": []}
    if product_graph_is_ready():
        try:
            result = get_shopify_recommendations(
                product_id,
                full=True,
                similar_products_per_brand=similar_products_per_brand,
                matchups_limit=matchups_limit,
            )
            return (
                _compatible_accessories_from_recs(result),
                _similar_products_from_recs(
                    result, per_brand_limit=similar_products_per_brand
                ),
                _public_matchups_from_recs(result),
            )
        except (ProductGraphUnavailableError, KeyError):
            pass
    return _compatible_accessories_for_chat(product_id), empty_similar, empty_matchups


def _merge_r32_warranty_into_specs(db: Session, sku: Any, specs: dict[str, Any]) -> dict[str, Any]:
    """Attach R-32 engineering warranty fields when the product SKU is known."""
    sku_text = str(sku or "").strip()
    if not sku_text:
        return specs
    product_map = load_engineering_product_map(db)
    engineering = product_map.get(sku_text.upper())
    if engineering is None:
        return specs
    warranties = warranty_specs_from_r32(
        extract_r32_specs_from_product(sku=engineering.sku, raw_json=engineering.raw_json)
    )
    if not warranties:
        return specs
    merged = dict(specs)
    for key, value in warranties.items():
        if key not in merged or merged[key] in (None, ""):
            merged[key] = value
    return merged


def execute_shopify_product_context(db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if count_records("products") == 0:
        payload = {"error": "Shopify products database is empty. Data has not been synced yet."}
        return _compact_json(payload), {"tool": "shopify_product_context", "count": 0}

    product_id = str(tool_input["product_id"]).strip()
    detail = get_product_detail(product_id)
    if detail is None:
        payload = {"error": f"Product '{product_id}' not found"}
        return _compact_json(payload), {"tool": "shopify_product_context", "count": 0}

    similar_per_brand = min(int(tool_input.get("similar_products_per_brand") or 8), 20)
    public_matchups_limit = min(int(tool_input.get("matchups_limit") or 25), 100)
    ahri_limit = min(int(tool_input.get("ahri_limit") or 8), 10)

    bought_view, similar_view, public_matchups = _graph_recs_for_chat(
        product_id,
        similar_products_per_brand=similar_per_brand,
        matchups_limit=public_matchups_limit,
    )
    ahri = shopify_product_hvac_matchups(
        db,
        product_id,
        limit=ahri_limit,
        prefer_higher_seer=True,
    )

    notes = get_product_notes(product_id)
    faq = get_product_faq(product_id)
    specs = _merge_r32_warranty_into_specs(db, detail.get("sku"), detail.get("specs") or {})
    product_view = {
        "id": detail.get("id"),
        "handle": detail.get("handle"),
        "title": detail.get("title"),
        "vendor": detail.get("vendor"),
        "product_type": detail.get("product_type"),
        "sku": detail.get("sku"),
        "status": detail.get("status"),
        "tags": detail.get("tags"),
        "description": detail.get("description"),
        "specs": specs,
        "notes": notes or "",
        "faq": faq,
        "variants": [
            {
                "id": v.get("id"),
                "sku": v.get("sku"),
                "title": v.get("title"),
                "inventory_quantity": v.get("inventory_quantity"),
                "available_for_sale": v.get("available_for_sale"),
            }
            for v in (detail.get("variants") or [])[:8]
        ],
    }
    # Existing AHRI workbook matchups (unchanged meaning of `matchups`).
    matchup_view = {
        "matched_type": ahri.matched_type,
        "matched_model": ahri.matched_model,
        "similar_matchups": _summarize_hvac_systems(ahri.similar_matchups, limit=ahri_limit),
        "bought_together": [
            {
                "type": item.type,
                "model": item.model,
                "matchup_count": item.matchup_count,
                "best_seer": item.best_seer,
            }
            for item in ahri.bought_together[:8]
        ],
    }
    # Extra: same recommendation blocks the public Shopify product API returns.
    public_recommendations = {
        "bought_together": bought_view,
        "similar_products": similar_view,
        "matchups": public_matchups,
    }
    summary = {
        "product_id": product_id,
        "product": product_view,
        "compatible_accessories": bought_view,
        "bought_together": bought_view,
        "similar_products": similar_view,
        "matchups": matchup_view,
        "public_recommendations": public_recommendations,
    }
    return _compact_json(summary), {
        "tool": "shopify_product_context",
        "product_id": product_id,
        "product": product_view,
        "matchup_count": len(matchup_view["similar_matchups"]),
        "bought_together_count": len(bought_view),
        "similar_brand_count": len(similar_view.get("brands") or []),
        "public_matchup_count": len(public_matchups.get("similar_matchups") or []),
    }


def execute_graph_product_neighborhood(
    _db: Session, tool_input: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    product_id = str(tool_input.get("product_id") or "").strip()
    payload = fetch_product_neighborhood(product_id)
    specs = {}
    if isinstance(payload.get("product"), dict):
        specs = payload["product"].get("specs") or {}
    preview = {
        "tool": "graph_product_neighborhood",
        "product_id": product_id,
        "has_error": "error" in payload,
        "warranty_keys": [k for k in specs if str(k).startswith("warranty_")],
    }
    return _compact_json(payload), preview


def execute_graph_accessories(_db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    product_id = str(tool_input.get("product_id") or "").strip()
    payload = fetch_graph_accessories(product_id)
    return _compact_json(payload), {
        "tool": "graph_accessories",
        "product_id": product_id,
        "count": payload.get("count") or 0,
    }


def execute_graph_similar_by_brand(
    _db: Session, tool_input: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    product_id = str(tool_input.get("product_id") or "").strip()
    per_brand = min(int(tool_input.get("per_brand") or 8), 8)
    payload = fetch_graph_similar(product_id, per_brand=per_brand)
    return _compact_json(payload), {
        "tool": "graph_similar_by_brand",
        "product_id": product_id,
        "brand_count": len(payload.get("brands") or []),
    }


def execute_graph_matchups(_db: Session, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    product_id = str(tool_input.get("product_id") or "").strip()
    limit = min(int(tool_input.get("limit") or 25), 25)
    payload = fetch_graph_matchups(product_id, limit=limit)
    return _compact_json(payload), {
        "tool": "graph_matchups",
        "product_id": product_id,
        "count": payload.get("count") or 0,
    }


def _properties_from_tool_input(tool_input: dict[str, Any]) -> dict[str, Any]:
    """Merge properties object with flat legacy filter fields."""
    merged: dict[str, Any] = {}
    raw_props = tool_input.get("properties")
    if isinstance(raw_props, dict):
        merged.update(raw_props)
    for key, value in tool_input.items():
        if key in {"properties", "limit", "node_type", "query", "product_id", "per_brand"}:
            continue
        if value is not None:
            merged[key] = value
    return merged


def execute_graph_search_nodes(
    _db: Session, tool_input: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    limit = min(int(tool_input.get("limit") or 20), 25)
    payload = search_graph_nodes(
        node_type=str(tool_input.get("node_type") or "").strip() or None,
        query=str(tool_input.get("query") or "").strip() or None,
        properties=_properties_from_tool_input(tool_input),
        limit=limit,
    )
    return _compact_json(payload), {
        "tool": "graph_search_nodes",
        "count": payload.get("count") or 0,
        "node_type": payload.get("node_type"),
    }


def execute_graph_search_by_specs(
    db: Session, tool_input: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    limit = min(int(tool_input.get("limit") or 20), 25)
    props = _properties_from_tool_input(tool_input)
    payload = search_catalog_by_properties(
        db,
        node_type="product",
        query=str(tool_input.get("query") or "").strip() or None,
        properties=props,
        limit=limit,
    )
    return _compact_json(payload), {
        "tool": "graph_search_by_specs",
        "count": payload.get("count") or 0,
        "properties": payload.get("properties") or props,
    }


TOOL_EXECUTORS: dict[str, Callable[[Session, dict[str, Any]], tuple[str, dict[str, Any]]]] = {
    "recommend_hvac": execute_recommend_hvac,
    "search_hvac_component": execute_search_hvac_component,
    "search_shopify_products": execute_search_shopify_products,
    "shopify_product_context": execute_shopify_product_context,
    "get_selected_product_context": execute_shopify_product_context,
    "graph_product_neighborhood": execute_graph_product_neighborhood,
    "graph_accessories": execute_graph_accessories,
    "graph_similar_by_brand": execute_graph_similar_by_brand,
    "graph_matchups": execute_graph_matchups,
    "graph_search_nodes": execute_graph_search_nodes,
    "graph_search_by_specs": execute_graph_search_by_specs,
}


_GRAPH_TOOL_NAMES = {
    "graph_product_neighborhood",
    "graph_accessories",
    "graph_similar_by_brand",
    "graph_matchups",
    "graph_search_nodes",
    "graph_search_by_specs",
}


def run_tool(
    db: Session,
    name: str,
    tool_input: dict[str, Any],
    *,
    forced_product_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    executor = TOOL_EXECUTORS.get(name)
    if executor is None:
        payload = {"error": f"Unknown tool: {name}"}
        return _compact_json(payload), {"tool": name, "error": "unknown_tool"}

    effective_input = dict(tool_input or {})
    # Only force product_id onto the selected-product context tools — graph tools
    # may intentionally load a different catalog product after search.
    if forced_product_id and name in {"shopify_product_context", "get_selected_product_context"}:
        effective_input["product_id"] = forced_product_id

    allowed_when_scoped = {
        "shopify_product_context",
        "get_selected_product_context",
        "search_shopify_products",
        *_GRAPH_TOOL_NAMES,
    }
    if forced_product_id and name not in allowed_when_scoped:
        payload = {
            "error": (
                f"Tool '{name}' is not available in product-scoped chat. "
                "Use get_selected_product_context, search_shopify_products, "
                "or the graph_* tools."
            )
        }
        return _compact_json(payload), {"tool": name, "error": "tool_not_allowed"}

    try:
        return executor(db, effective_input)
    except Exception as exc:  # noqa: BLE001 — surface tool failures to the model
        payload = {"error": str(exc)}
        return _compact_json(payload), {"tool": name, "error": str(exc)}
