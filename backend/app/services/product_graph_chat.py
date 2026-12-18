"""Typed read-only ProductGraph queries for chat (no free-form Cypher)."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.knowledge_graph.neo4j_client import neo4j_client
from app.models.engineering_product import EngineeringProduct
from app.services.chat.sanitize import _is_price_key
from app.services.product_graph_public import (
    ProductGraphUnavailableError,
    ensure_product_graph_indexes,
    get_accessories_graph,
    get_product_matchups_graph,
    get_similar_products_graph,
    product_graph_is_ready,
)
from app.services.r32_graph_specs import extract_r32_specs_from_product
from app.shopify.product_specs import CHAT_SPEC_KEYS, compact_specs_for_chat

_MAX_FAQ_ITEMS = 8
_MAX_ACCESSORIES = 24
_MAX_SIMILAR_PER_BRAND = 8
_MAX_MATCHUPS = 25
_MAX_GRAPH_SEARCH = 25
_MAX_PROPERTY_FILTERS = 12

# Property keys must look like Neo4j-safe identifiers (values are parameterized).
_PROP_KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# Chat-safe node types (exclude customer/order/line_item PII).
_SEARCHABLE_NODE_TYPES: frozenset[str] = frozenset(
    {
        "product",
        "variant",
        "outdoor",
        "coil",
        "furnace",
        "certification",
        "brand",
        "accessory",
        "category",
        "refrigerant",
        "faq",
        "notes",
    }
)

_BLOCKED_NODE_TYPES: frozenset[str] = frozenset({"customer", "order", "line_item"})


def _node_id(product_id: str) -> str:
    cleaned = product_id.strip()
    if cleaned.startswith("product:"):
        return cleaned
    return f"product:{cleaned}"


def _shopify_id(product_id: str) -> str:
    cleaned = product_id.strip()
    if cleaned.startswith("product:"):
        return cleaned.split(":", 1)[1]
    return cleaned


def _ensure_graph() -> None:
    if not product_graph_is_ready():
        raise ProductGraphUnavailableError("Product graph is not available")
    ensure_product_graph_indexes()


def _props_to_specs(props: dict[str, Any]) -> dict[str, Any]:
    raw = {key: props[key] for key in CHAT_SPEC_KEYS if key in props and props[key] is not None}
    return compact_specs_for_chat(raw)


def _parse_faq_content(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            items = json.loads(text)
        except json.JSONDecodeError:
            return []
    else:
        return []
    if not isinstance(items, list):
        return []
    out: list[dict[str, str]] = []
    for item in items[:_MAX_FAQ_ITEMS]:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if question or answer:
            out.append({"question": question, "answer": answer})
    return out


def _compact_search_specs(specs: dict[str, Any]) -> dict[str, Any]:
    """Return all non-null spec fields (not a fixed allowlist)."""
    return compact_specs_for_chat(
        {key: value for key, value in specs.items() if value is not None and value != ""}
    )


def _normalize_filter_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _valid_property_key(key: str) -> bool:
    return bool(key and _PROP_KEY_RE.match(key))


def _normalize_property_filters(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    active: dict[str, Any] = {}
    for key, value in raw.items():
        if value is None or str(value).strip() == "":
            continue
        key_text = str(key).strip()
        if not _valid_property_key(key_text):
            continue
        active[key_text] = value
        if len(active) >= _MAX_PROPERTY_FILTERS:
            break
    return active


def _value_matches(stored: Any, expected: Any) -> bool:
    if stored is None:
        return False
    try:
        if float(stored) == float(expected):
            return True
    except (TypeError, ValueError):
        pass
    return _normalize_filter_text(stored) == _normalize_filter_text(expected)


def _clean_node_properties(props: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in props.items():
        if key in {"raw_json", "all_fields"} or _is_price_key(str(key)):
            continue
        cleaned[key] = value
    return cleaned


def _node_label(props: dict[str, Any]) -> str:
    for key in ("title", "model", "name", "label", "handle", "ahri_number", "sku", "id"):
        value = props.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return str(props.get("id") or "")


def _graph_node_result(props: dict[str, Any]) -> dict[str, Any]:
    node_type = str(props.get("type") or "")
    shopify_id = props.get("shopify_id")
    return {
        "node_type": node_type,
        "id": props.get("id"),
        "label": _node_label(props),
        "shopify_id": str(shopify_id) if shopify_id is not None else None,
        "handle": props.get("handle"),
        "properties": _clean_node_properties(props),
    }


def search_graph_nodes(
    *,
    node_type: str | None = None,
    query: str | None = None,
    properties: dict[str, Any] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search ProductGraphNode rows by type, text, and ANY property (dynamic keys)."""
    _ensure_graph()
    active_filters = _normalize_property_filters(properties)
    q = str(query or "").strip().lower()
    if not active_filters and not q:
        return {
            "error": "Provide a text query and/or at least one property filter",
            "items": [],
        }

    type_filter = str(node_type or "").strip().lower() or None
    if type_filter and type_filter in _BLOCKED_NODE_TYPES:
        return {"error": f"Node type '{type_filter}' is not searchable in chat", "items": []}
    if type_filter and type_filter not in _SEARCHABLE_NODE_TYPES:
        return {
            "error": (
                f"Unknown node_type '{type_filter}'. "
                f"Use one of: {', '.join(sorted(_SEARCHABLE_NODE_TYPES))}"
            ),
            "items": [],
        }

    cap = min(max(int(limit), 1), _MAX_GRAPH_SEARCH)
    params: dict[str, Any] = {
        "q": q,
        "limit": cap,
        "blocked_types": sorted(_BLOCKED_NODE_TYPES),
    }
    where_parts = ["NOT n.type IN $blocked_types"]

    if type_filter:
        where_parts.append("n.type = $node_type")
        params["node_type"] = type_filter
    else:
        params["node_type"] = None

    if q:
        where_parts.append(
            """
            (
              toLower(coalesce(n.title, '')) CONTAINS $q
              OR toLower(coalesce(n.model, '')) CONTAINS $q
              OR toLower(coalesce(n.label, '')) CONTAINS $q
              OR toLower(coalesce(n.name, '')) CONTAINS $q
              OR toLower(coalesce(n.handle, '')) CONTAINS $q
              OR toLower(coalesce(n.sku, '')) CONTAINS $q
              OR toLower(coalesce(n.vendor, '')) CONTAINS $q
              OR toLower(coalesce(n.product_type, '')) CONTAINS $q
              OR toLower(coalesce(n.ahri_number, '')) CONTAINS $q
              OR toLower(coalesce(n.tags, '')) CONTAINS $q
            )
            """
        )

    for index, (key, value) in enumerate(active_filters.items()):
        params[f"prop_key_{index}"] = key
        params[f"prop_val_{index}"] = value
        params[f"prop_val_str_{index}"] = str(value)
        where_parts.append(
            f"(n[$prop_key_{index}] = $prop_val_{index} "
            f"OR toString(n[$prop_key_{index}]) = $prop_val_str_{index})"
        )

    where_parts.append(
        "(coalesce(n.type, '') <> 'product' OR toLower(coalesce(n.status, '')) <> 'draft')"
    )

    cypher = f"""
        MATCH (n:ProductGraphNode)
        WHERE {" AND ".join(where_parts)}
        RETURN properties(n) AS props
        ORDER BY coalesce(n.title, n.model, n.label, n.name, n.id)
        LIMIT $limit
    """

    with neo4j_client.session() as session:
        rows = session.run(cypher, **params).data()

    items = [_graph_node_result(dict(row.get("props") or {})) for row in rows]
    return {
        "node_type": type_filter,
        "query": q or None,
        "properties": active_filters,
        "count": len(items),
        "items": items,
        "source": "product_graph",
    }


def _lookup_shopify_by_sku(sku: str) -> dict[str, Any] | None:
    if not product_graph_is_ready():
        return None
    try:
        with neo4j_client.session() as session:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})-[:HAS_VARIANT]->(v:ProductGraphNode {type:'variant'})
                WHERE toUpper(coalesce(v.sku, '')) = $sku
                  AND p.shopify_id IS NOT NULL
                  AND toLower(coalesce(p.status, '')) <> 'draft'
                RETURN toString(p.shopify_id) AS id,
                       p.handle AS handle,
                       p.title AS title,
                       p.vendor AS vendor,
                       p.product_type AS product_type
                ORDER BY coalesce(v.position, 999999)
                LIMIT 1
                """,
                sku=sku.strip().upper(),
            ).single()
    except Exception:
        return None
    if row is None:
        return None
    return dict(row)


def search_products_by_r32_specs(
    db: Session,
    *,
    filters: dict[str, Any],
    limit: int = 20,
) -> dict[str, Any]:
    """Find engineering rows matching ANY extracted R32 spec property."""
    active = _normalize_property_filters(filters)
    if not active:
        return {
            "error": "At least one property filter is required",
            "items": [],
        }

    cap = min(max(int(limit), 1), _MAX_GRAPH_SEARCH)
    items: list[dict[str, Any]] = []

    for product in db.query(EngineeringProduct).all():
        sku = (product.sku or "").strip()
        if not sku:
            continue
        specs = extract_r32_specs_from_product(sku=product.sku, raw_json=product.raw_json)
        if not specs:
            continue
        if not all(
            _value_matches(specs.get(key), value)
            for key, value in active.items()
        ):
            continue

        shopify = _lookup_shopify_by_sku(sku)
        item: dict[str, Any] = {
            "sku": sku,
            "model": specs.get("model") or sku,
            "title": product.short_description or sku,
            "product_type": product.product_type,
            "product_category": product.product_category,
            "specs": _compact_search_specs(specs),
            "in_shopify_catalog": shopify is not None,
        }
        if shopify:
            item.update(
                {
                    "id": shopify.get("id"),
                    "handle": shopify.get("handle"),
                    "title": shopify.get("title") or item["title"],
                    "vendor": shopify.get("vendor") or specs.get("brand"),
                    "product_type": shopify.get("product_type") or item["product_type"],
                }
            )
        else:
            item["vendor"] = specs.get("brand")
        items.append(item)

    items.sort(key=lambda row: (row.get("sku") or "").upper())
    items = items[:cap]
    return {
        "filters": active,
        "count": len(items),
        "items": items,
        "source": "r32_engineering",
    }


def search_catalog_by_properties(
    db: Session,
    *,
    node_type: str | None = "product",
    query: str | None = None,
    properties: dict[str, Any] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Graph node search plus R32 engineering rows (merged, deduped by SKU)."""
    active = _normalize_property_filters(properties)
    q = str(query or "").strip() or None
    cap = min(max(int(limit), 1), _MAX_GRAPH_SEARCH)

    graph_payload: dict[str, Any] = {"items": [], "count": 0}
    try:
        graph_payload = search_graph_nodes(
            node_type=node_type,
            query=query,
            properties=active,
            limit=cap,
        )
    except ProductGraphUnavailableError:
        graph_payload = {"items": [], "count": 0, "error": "product graph unavailable"}

    r32_payload = search_products_by_r32_specs(db, filters=active, limit=cap)

    merged: list[dict[str, Any]] = []
    seen_skus: set[str] = set()

    for item in graph_payload.get("items") or []:
        props = item.get("properties") or {}
        sku = str(props.get("sku") or props.get("model") or "").strip().upper()
        if sku:
            seen_skus.add(sku)
        merged.append(
            {
                "source": "product_graph",
                "node_type": item.get("node_type"),
                "id": item.get("shopify_id") or item.get("id"),
                "handle": item.get("handle"),
                "label": item.get("label"),
                "sku": props.get("sku") or props.get("model"),
                "properties": props,
            }
        )

    for item in r32_payload.get("items") or []:
        sku = str(item.get("sku") or "").strip().upper()
        if sku and sku in seen_skus:
            continue
        merged.append(
            {
                "source": "r32_engineering",
                "node_type": "product",
                "id": item.get("id"),
                "handle": item.get("handle"),
                "label": item.get("title"),
                "sku": item.get("sku"),
                "properties": item.get("specs") or {},
                "in_shopify_catalog": item.get("in_shopify_catalog"),
            }
        )

    merged = merged[:cap]
    return {
        "node_type": node_type,
        "query": q,
        "properties": active,
        "count": len(merged),
        "items": merged,
        "sources": ["product_graph", "r32_engineering"],
    }


def fetch_product_neighborhood(product_id: str) -> dict[str, Any]:
    """Product node + brand + variant SKUs + components + FAQ + notes + chat specs."""
    cleaned = str(product_id or "").strip()
    if not cleaned:
        return {"error": "product_id is required"}

    _ensure_graph()
    node_id = _node_id(cleaned)
    shopify_id = _shopify_id(cleaned)

    with neo4j_client.session() as session:
        row = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
            OPTIONAL MATCH (p)-[:MADE_BY]->(b:ProductGraphNode {type:'brand'})
            OPTIONAL MATCH (p)-[:HAS_VARIANT]->(v:ProductGraphNode {type:'variant'})
            WITH p, b, v
            ORDER BY coalesce(v.position, 999999)
            WITH p, b, [sku IN collect(DISTINCT v.sku) WHERE sku IS NOT NULL AND trim(toString(sku)) <> ''] AS skus
            OPTIONAL MATCH (p)-[:MATCHES_COMPONENT]->(c:ProductGraphNode)
            WHERE c.type IN ['outdoor', 'coil', 'furnace']
            WITH p, b, skus,
                 collect(DISTINCT {
                   type: c.type,
                   model: coalesce(c.model, c.label, c.id)
                 }) AS components
            OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {type:'faq'})
            OPTIONAL MATCH (p)-[:HAS_NOTES]->(n:ProductGraphNode {type:'notes'})
            RETURN properties(p) AS props,
                   b.name AS brand_name,
                   b.image_url AS brand_logo,
                   skus AS variant_skus,
                   [comp IN components WHERE comp.type IS NOT NULL] AS components,
                   f.content AS faq_content,
                   n.content AS notes
            LIMIT 1
            """,
            node_id=node_id,
            shopify_id=shopify_id,
        ).single()

    if row is None:
        return {"error": f"Product '{cleaned}' not found in product graph"}

    props = dict(row.get("props") or {})
    product_id_out = str(props.get("shopify_id") or shopify_id)
    primary_sku = None
    variant_skus = [str(s).strip() for s in (row.get("variant_skus") or []) if str(s).strip()]
    if variant_skus:
        primary_sku = variant_skus[0]
    elif props.get("sku"):
        primary_sku = str(props["sku"]).strip() or None

    product = {
        "id": product_id_out,
        "handle": props.get("handle"),
        "title": props.get("title"),
        "vendor": props.get("vendor"),
        "product_type": props.get("product_type"),
        "sku": primary_sku,
        "status": props.get("status"),
        "specs": _props_to_specs(props),
    }
    brand = None
    if row.get("brand_name") or row.get("brand_logo"):
        brand = {
            "name": row.get("brand_name"),
            "image_url": row.get("brand_logo"),
        }

    return {
        "product": product,
        "brand": brand,
        "variant_skus": variant_skus[:16],
        "components": row.get("components") or [],
        "faq": _parse_faq_content(row.get("faq_content")),
        "notes": (str(row.get("notes") or "").strip() or ""),
    }


def fetch_graph_accessories(product_id: str) -> dict[str, Any]:
    cleaned = str(product_id or "").strip()
    if not cleaned:
        return {"error": "product_id is required", "items": []}

    _ensure_graph()
    try:
        recommendations = get_accessories_graph(cleaned)
    except KeyError:
        return {"error": f"Product '{cleaned}' not found", "items": []}

    items: list[dict[str, Any]] = []
    for rec in recommendations[:_MAX_ACCESSORIES]:
        summary = rec.product
        items.append(
            {
                "id": summary.id,
                "handle": summary.handle,
                "title": summary.title,
                "vendor": summary.vendor,
                "product_type": summary.product_type,
                "sku": summary.sku,
                "status": summary.status,
                "reason": rec.reason,
            }
        )
    return {
        "product_id": _shopify_id(cleaned),
        "count": len(items),
        "items": items,
    }


def fetch_graph_similar(product_id: str, *, per_brand: int = 8) -> dict[str, Any]:
    cleaned = str(product_id or "").strip()
    if not cleaned:
        return {"error": "product_id is required"}

    limit = min(max(int(per_brand), 1), _MAX_SIMILAR_PER_BRAND)
    _ensure_graph()
    try:
        similar = get_similar_products_graph(cleaned, per_brand=limit)
    except KeyError:
        return {"error": f"Product '{cleaned}' not found"}

    brands: list[dict[str, Any]] = []
    for brand in similar.brands:
        brands.append(
            {
                "vendor": brand.vendor,
                "logo": brand.logo,
                "products": [
                    {
                        "id": p.id,
                        "handle": p.handle,
                        "title": p.title,
                        "vendor": p.vendor,
                        "product_type": p.product_type,
                        "sku": p.sku,
                        "status": p.status,
                    }
                    for p in brand.products[:limit]
                ],
            }
        )
    return {
        "product_id": similar.product_id,
        "category": similar.category,
        "current_vendor": similar.current_vendor,
        "brands": brands,
    }


def fetch_graph_matchups(product_id: str, *, limit: int = 25) -> dict[str, Any]:
    cleaned = str(product_id or "").strip()
    if not cleaned:
        return {"error": "product_id is required"}

    cap = min(max(int(limit), 1), _MAX_MATCHUPS)
    _ensure_graph()
    matchups = get_product_matchups_graph(cleaned, limit=cap)
    return {
        "product_id": _shopify_id(cleaned),
        "query": matchups.query,
        "count": len(matchups.similar_matchups),
        "similar_matchups": [
            {"id": ref.id, "handle": ref.handle} for ref in matchups.similar_matchups[:cap]
        ],
    }
