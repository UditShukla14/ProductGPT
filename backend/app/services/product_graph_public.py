"""Public Shopify recommendations via merged ProductGraphNode (no SQLite catalog scans)."""

from __future__ import annotations

import ast
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.knowledge_graph.neo4j_client import neo4j_client
from app.schemas.shopify_catalog import (
    ShopifyCategoryBrandGroup,
    ShopifyProductRecommendation,
    ShopifyProductSummary,
    ShopifyPublicBrandGroup,
    ShopifyPublicMatchups,
    ShopifyPublicProductRef,
    ShopifyPublicProductResponse,
    ShopifyPublicSimilarProducts,
    ShopifyRecommendationsResponse,
    ShopifySameCategoryByBrandResponse,
    ShopifyUiRecommendationsResponse,
)
from app.shopify.catalog import (
    _BTU_TOLERANCE,
    _SAME_CAPACITY_ONLY_KINDS,
    _extract_product_profile,
    _first_str,
    _related_similarity_score,
    build_match_keywords,
)
from app.text_canon import values_similar

_LUCENE_SPECIAL_RE = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_SEARCH_CANDIDATE_LIMIT = 40

_SCHEMA_QUERIES = (
    "CREATE INDEX product_graph_node_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.id)",
    "CREATE INDEX product_graph_node_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.type)",
    "CREATE INDEX product_graph_product_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.product_type)",
    "CREATE INDEX product_graph_vendor IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.vendor)",
    "CREATE INDEX product_graph_shopify_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.shopify_id)",
    "CREATE INDEX product_graph_btu IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.btu)",
    (
        "CREATE FULLTEXT INDEX product_graph_ft_search IF NOT EXISTS "
        "FOR (n:ProductGraphNode) ON EACH [n.title, n.handle, n.vendor, n.product_type, n.tags, n.model, n.sku]"
    ),
)

_SIMILAR_CANDIDATE_LIMIT = 500
_SIMILAR_SAME_VENDOR_LIMIT = 120
_indexes_ready = False
_kind_product_types_cache: dict[str, tuple[str, ...]] = {}
_all_product_types_cache: tuple[str, ...] | None = None
# Coarse fallbacks when product_type is empty — not typo fixes.
_KIND_TITLE_FRAGMENTS: dict[str, tuple[str, ...]] = {
    "mini_split_system": ("mini split", "mini-split", "ductless"),
    "multi_position_system": ("multi position", "multi-position"),
    "ptac": ("ptac",),
    "vtac": ("vtac", "vertical zoneline"),
    "package_system": ("package", "packaged"),
}


class ProductGraphUnavailableError(RuntimeError):
    """Raised when ProductGraphNode data is required but Neo4j is offline/empty."""


def _ensure_connected() -> None:
    if not neo4j_client.enabled:
        raise ProductGraphUnavailableError("Neo4j is disabled")
    if not neo4j_client.is_connected and not neo4j_client.connect():
        raise ProductGraphUnavailableError("Neo4j is not available")


def product_graph_is_ready() -> bool:
    try:
        _ensure_connected()
        with neo4j_client.session() as session:
            row = session.run(
                "MATCH (n:ProductGraphNode {type:'product'}) RETURN n.id AS id LIMIT 1"
            ).single()
            return row is not None
    except Exception:
        return False


def ensure_product_graph_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    _ensure_connected()
    with neo4j_client.session() as session:
        for query in _SCHEMA_QUERIES:
            session.run(query)
    _indexes_ready = True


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


def _parse_tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if item is not None and str(item).strip()]
    if not isinstance(raw, str) or not raw.strip():
        return []
    text = raw.strip()
    try:
        parsed = ast.literal_eval(text)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if item is not None and str(item).strip()]
    except (SyntaxError, ValueError):
        pass
    return [part.strip() for part in text.split(",") if part.strip()]


def _status_value(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _is_active_status(status: Any) -> bool:
    """Sellable Shopify products only — missing/null is not treated as active."""
    return str(status or "").strip().lower() == "active"


def _active_public_ref(
    product_id: str | None,
    handle: str | None,
    status: Any = None,
) -> ShopifyPublicProductRef | None:
    ref = _ref(product_id, handle, status)
    if ref is None or not _is_active_status(ref.status):
        return None
    return ref


def _filter_active_recommendations(
    items: list[ShopifyProductRecommendation],
) -> list[ShopifyProductRecommendation]:
    return [
        item
        for item in items
        if _is_active_status(item.product.status)
    ]


def _filter_active_similar(
    similar: ShopifySameCategoryByBrandResponse,
) -> ShopifySameCategoryByBrandResponse:
    brands: list[ShopifyCategoryBrandGroup] = []
    for brand in similar.brands:
        products = [
            product
            for product in brand.products
            if _is_active_status(product.status)
        ]
        if not products:
            continue
        brands.append(
            ShopifyCategoryBrandGroup(
                vendor=brand.vendor,
                logo=brand.logo,
                products=products,
            )
        )
    return ShopifySameCategoryByBrandResponse(
        product_id=similar.product_id,
        category=similar.category,
        current_vendor=similar.current_vendor,
        match_keywords=similar.match_keywords,
        brands=brands,
    )


def _filter_active_matchups(matchups: ShopifyPublicMatchups) -> ShopifyPublicMatchups:
    refs = [
        ref
        for ref in matchups.similar_matchups
        if _is_active_status(ref.status)
    ]
    return ShopifyPublicMatchups(query=matchups.query, similar_matchups=refs)


def _ref(
    product_id: str | None,
    handle: str | None,
    status: Any = None,
) -> ShopifyPublicProductRef | None:
    if not product_id:
        return None
    return ShopifyPublicProductRef(
        id=str(product_id),
        handle=handle,
        status=_status_value(status),
    )


def _summary_from_row(row: dict[str, Any]) -> ShopifyProductSummary | None:
    product_id = str(row.get("id") or "").strip()
    if not product_id:
        return None
    title = (row.get("title") or "").strip() or product_id
    return ShopifyProductSummary(
        id=product_id,
        title=title,
        vendor=row.get("vendor"),
        product_type=row.get("product_type"),
        sku=row.get("sku"),
        price=row.get("price") if row.get("price") is not None else None,
        image_url=row.get("image_url"),
        status=_status_value(row.get("status")),
        handle=row.get("handle"),
    )


def _row_to_product(row: dict[str, Any]) -> dict[str, Any]:
    product: dict[str, Any] = {
        "id": str(row.get("id") or ""),
        "handle": row.get("handle"),
        "vendor": row.get("vendor"),
        "title": row.get("title") or "",
        "product_type": row.get("product_type") or "",
        "tags": _parse_tags(row.get("tags")),
        "description": row.get("description") or "",
        "image_url": row.get("image_url"),
    }
    for key in (
        "btu",
        "afue",
        "seer",
        "voltage",
        "refrigerant",
        "stages",
        "motor_type",
        "airflow",
        "model",
        "function_category",
    ):
        if row.get(key) is not None:
            product[key] = row[key]
    return product


def _fetch_product(product_id: str) -> dict[str, Any] | None:
    node_id = _node_id(product_id)
    shopify_id = _shopify_id(product_id)
    with neo4j_client.session() as session:
        row = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
            OPTIONAL MATCH (p)-[:MADE_BY]->(b:ProductGraphNode {type:'brand'})
            RETURN toString(p.shopify_id) AS id,
                   p.handle AS handle,
                   p.vendor AS vendor,
                   p.title AS title,
                   p.product_type AS product_type,
                   p.status AS status,
                   p.tags AS tags,
                   p.description AS description,
                   p.image_url AS image_url,
                   p.btu AS btu,
                   p.afue AS afue,
                   p.seer AS seer,
                   p.voltage AS voltage,
                   p.refrigerant AS refrigerant,
                   p.stages AS stages,
                   p.motor_type AS motor_type,
                   p.airflow AS airflow,
                   p.model AS model,
                   p.function_category AS function_category,
                   b.name AS brand_name,
                   b.image_url AS brand_logo
            LIMIT 1
            """,
            node_id=node_id,
            shopify_id=shopify_id,
        ).single()
    if row is None:
        return None
    return dict(row)


def _bought_together_summaries(
    product_id: str,
    *,
    one_per_category: bool = False,
) -> list[ShopifyProductRecommendation]:
    """Compatible accessories from option-set HAS_ACCESSORY edges (not order co-purchase).

    When one_per_category=True, keep one accessory per option-set element label
    (`r.label` = Worxstream `elements[].label`).
    """
    node_id = _node_id(product_id)
    shopify_id = _shopify_id(product_id)
    with neo4j_client.session() as session:
        if one_per_category:
            rows = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $id OR toString(p.shopify_id) = $shopify_id
                MATCH (p)-[r:HAS_ACCESSORY]->(p2:ProductGraphNode {type:'product'})
                WHERE p2.shopify_id IS NOT NULL
                  AND toLower(trim(coalesce(p2.status, ''))) = 'active'
                WITH p2, r,
                     toLower(coalesce(nullif(trim(coalesce(r.label, '')), ''),
                                      '_uncategorized')) AS category
                ORDER BY category, coalesce(p2.title, '')
                OPTIONAL MATCH (p2)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
                WITH category, p2, r, pv
                ORDER BY category, coalesce(p2.title, ''), coalesce(pv.position, 999999)
                WITH category, p2,
                     head(collect(r)) AS rel,
                     head(collect(pv)) AS primary_variant
                ORDER BY category, coalesce(p2.title, '')
                WITH category,
                     head(collect({
                       id: toString(p2.shopify_id),
                       handle: p2.handle,
                       title: p2.title,
                       vendor: p2.vendor,
                       product_type: p2.product_type,
                       status: p2.status,
                       image_url: p2.image_url,
                       sku: primary_variant.sku,
                       price: toString(primary_variant.price),
                       accessory_label: rel.label
                     })) AS row
                RETURN row.id AS id,
                       row.handle AS handle,
                       row.title AS title,
                       row.vendor AS vendor,
                       row.product_type AS product_type,
                       row.status AS status,
                       row.image_url AS image_url,
                       row.sku AS sku,
                       row.price AS price,
                       row.accessory_label AS accessory_label
                ORDER BY category, coalesce(row.title, '')
                """,
                id=node_id,
                shopify_id=shopify_id,
            ).data()
        else:
            rows = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $id OR toString(p.shopify_id) = $shopify_id
                MATCH (p)-[r:HAS_ACCESSORY]->(p2:ProductGraphNode {type:'product'})
                WHERE p2.shopify_id IS NOT NULL
                  AND toLower(trim(coalesce(p2.status, ''))) = 'active'
                WITH p2, r
                ORDER BY coalesce(r.label, ''), coalesce(p2.title, '')
                OPTIONAL MATCH (p2)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
                WITH p2, r, pv
                ORDER BY coalesce(r.label, ''), coalesce(p2.title, ''),
                         coalesce(pv.position, 999999)
                WITH p2,
                     head(collect(r)) AS rel,
                     head(collect(pv)) AS primary_variant
                RETURN toString(p2.shopify_id) AS id,
                       p2.handle AS handle,
                       p2.title AS title,
                       p2.vendor AS vendor,
                       p2.product_type AS product_type,
                       p2.status AS status,
                       p2.image_url AS image_url,
                       primary_variant.sku AS sku,
                       toString(primary_variant.price) AS price,
                       rel.label AS accessory_label
                ORDER BY coalesce(rel.label, ''), coalesce(p2.title, '')
                """,
                id=node_id,
                shopify_id=shopify_id,
            ).data()

    recommendations: list[ShopifyProductRecommendation] = []
    for row in rows:
        summary = _summary_from_row(row)
        if summary is None or not _is_active_status(summary.status):
            continue
        label = (row.get("accessory_label") or "").strip()
        recommendations.append(
            ShopifyProductRecommendation(
                product=summary,
                order_count=None,
                reason=f"Compatible: {label}" if label else "Compatible accessory",
            )
        )
    return recommendations


def _kind_fragments(kind: str, product_type: str) -> list[str]:
    if kind in _KIND_TITLE_FRAGMENTS:
        return list(_KIND_TITLE_FRAGMENTS[kind])
    if kind.startswith("type:") and product_type:
        tokens = product_type.lower().strip()
        if tokens:
            return [tokens[:48]]
    return []


def _all_distinct_product_types() -> list[str]:
    """Cached DISTINCT product_type values from ProductGraphNode (~hundreds)."""
    global _all_product_types_cache
    if _all_product_types_cache is not None:
        return list(_all_product_types_cache)

    with neo4j_client.session() as session:
        rows = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.product_type IS NOT NULL AND trim(p.product_type) <> ''
            RETURN DISTINCT p.product_type AS product_type
            """
        ).data()
    types = sorted(
        {
            str(row["product_type"]).strip()
            for row in rows
            if row.get("product_type") and str(row["product_type"]).strip()
        }
    )
    _all_product_types_cache = tuple(types)
    return types


def clear_product_type_caches() -> None:
    """Drop cached product_type lists (call after ProductGraph rebuild)."""
    global _all_product_types_cache
    _all_product_types_cache = None
    _kind_product_types_cache.clear()


def _product_types_for_fragments(fragments: list[str]) -> list[str]:
    """Resolve kind fragments to concrete product_type values (index-friendly IN)."""
    cache_key = "|".join(fragments)
    cached = _kind_product_types_cache.get(cache_key)
    if cached is not None:
        return list(cached)

    with neo4j_client.session() as session:
        rows = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.product_type IS NOT NULL
              AND any(
                frag IN $fragments WHERE
                  toLower(p.product_type) CONTAINS frag
              )
            RETURN DISTINCT p.product_type AS product_type
            """,
            fragments=fragments,
        ).data()
    types = sorted(
        {
            str(row["product_type"]).strip()
            for row in rows
            if row.get("product_type") and str(row["product_type"]).strip()
        }
    )
    _kind_product_types_cache[cache_key] = tuple(types)
    return types


def _similar_product_types(product_type: str, kind: str) -> list[str]:
    """Product types in the same canonical category (generic typo/format fix).

    Prefers folded-token similarity over hardcoded phrase lists. Falls back to
    kind fragments only when the source has no usable product_type.
    """
    normalized = product_type.strip()
    if normalized:
        matched = [
            candidate
            for candidate in _all_distinct_product_types()
            if values_similar(normalized, candidate)
        ]
        if matched:
            return matched

    fragments = _kind_fragments(kind, product_type)
    if not fragments:
        return [normalized] if normalized else []
    return _product_types_for_fragments(fragments)


def _btu_search_tokens(btu: int | None) -> list[str]:
    if btu is None:
        return []
    tokens = {str(btu), f"{btu:,}"}
    # Near-capacity titles (catalog uses ±1000).
    for delta in (500, 1000):
        for value in (btu - delta, btu + delta):
            if value > 0:
                tokens.add(str(value))
                tokens.add(f"{value:,}")
    return sorted(tokens)


def _similar_candidates(source: dict[str, Any], *, limit: int) -> list[dict[str, Any]]:
    profile = _extract_product_profile(source)
    vendor = (_first_str(source, "vendor") or "").strip()
    product_type = (_first_str(source, "product_type", "type") or "").strip()
    btu = profile.get("btu")
    btu_tokens = _btu_search_tokens(btu)
    btu_lo = (btu - _BTU_TOLERANCE) if isinstance(btu, int) else None
    btu_hi = (btu + _BTU_TOLERANCE) if isinstance(btu, int) else None
    # Same canonical category may include other tonnages for ducted/package lines.
    allow_capacity_variants = profile["kind"] not in _SAME_CAPACITY_ONLY_KINDS and not str(
        profile["kind"]
    ).startswith("type:")

    def _run(
        types: list[str],
        *,
        use_btu: bool,
        vendor_mode: str,
        row_limit: int,
    ) -> list[dict[str, Any]]:
        if not types:
            return []
        with neo4j_client.session() as session:
            return session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.product_type IN $types
                  AND (
                    $vendor_mode = 'any'
                    OR ($vendor_mode = 'same' AND toLower(coalesce(p.vendor, '')) = toLower($vendor))
                    OR ($vendor_mode = 'other' AND toLower(coalesce(p.vendor, '')) <> toLower($vendor))
                  )
                  AND p.shopify_id IS NOT NULL
                  AND toLower(trim(coalesce(p.status, ''))) = 'active'
                  AND (
                    $use_btu = false OR (
                      p.btu IS NOT NULL
                      AND p.btu >= $btu_lo
                      AND p.btu <= $btu_hi
                    ) OR (
                      p.btu IS NULL AND any(
                        token IN $btu_tokens WHERE
                          toLower(coalesce(p.title, '')) CONTAINS token
                          OR toLower(coalesce(p.tags, '')) CONTAINS token
                      )
                    )
                  )
                OPTIONAL MATCH (p)-[:MADE_BY]->(b:ProductGraphNode {type:'brand'})
                RETURN toString(p.shopify_id) AS id,
                       p.handle AS handle,
                       p.vendor AS vendor,
                       p.title AS title,
                       p.product_type AS product_type,
                       p.status AS status,
                       p.tags AS tags,
                       p.description AS description,
                       p.image_url AS image_url,
                       p.btu AS btu,
                       p.afue AS afue,
                       p.seer AS seer,
                       p.voltage AS voltage,
                       p.refrigerant AS refrigerant,
                       p.stages AS stages,
                       p.motor_type AS motor_type,
                       p.airflow AS airflow,
                       p.model AS model,
                       p.function_category AS function_category,
                       coalesce(b.image_url, '') AS brand_logo
                LIMIT $limit
                """,
                types=types,
                vendor=vendor,
                vendor_mode=vendor_mode,
                use_btu=use_btu,
                btu_tokens=btu_tokens,
                btu_lo=btu_lo if btu_lo is not None else 0,
                btu_hi=btu_hi if btu_hi is not None else 0,
                limit=row_limit,
            ).data()

    def _collect(types: list[str], *, use_btu: bool) -> list[dict[str, Any]]:
        if not types:
            return []
        if not vendor:
            return _run(types, use_btu=use_btu, vendor_mode="any", row_limit=limit)
        same = _run(
            types,
            use_btu=use_btu,
            vendor_mode="same",
            row_limit=_SIMILAR_SAME_VENDOR_LIMIT,
        )
        others = _run(
            types,
            use_btu=use_btu,
            vendor_mode="other",
            row_limit=limit,
        )
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        for row in (*same, *others):
            rid = str(row.get("id") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            merged.append(row)
        return merged

    type_list = _similar_product_types(product_type, profile["kind"])
    if not type_list:
        return []

    if allow_capacity_variants:
        return _collect(type_list, use_btu=False)

    if btu_tokens or btu is not None:
        narrowed = _collect(type_list, use_btu=True)
        if narrowed:
            return narrowed
    return _collect(type_list, use_btu=False)


def _similar_products(
    product_id: str,
    source_row: dict[str, Any],
    *,
    per_brand_limit: int,
) -> ShopifySameCategoryByBrandResponse:
    """Score related products once; callers project to slim refs when full=false."""
    source = _row_to_product(source_row)
    current_vendor = (_first_str(source, "vendor") or "").strip() or None
    category = (_first_str(source, "product_type", "type") or "").strip() or None
    match_keywords = build_match_keywords(source)
    source_profile = _extract_product_profile(source)
    candidates = _similar_candidates(source, limit=_SIMILAR_CANDIDATE_LIMIT)

    by_vendor: dict[str, list[tuple[int, ShopifyProductSummary]]] = {}
    brand_logos: dict[str, str] = {}
    for row in candidates:
        candidate_id = str(row.get("id") or "")
        if not candidate_id or candidate_id == _shopify_id(product_id):
            continue
        candidate = _row_to_product(row)
        score = _related_similarity_score(
            source, candidate, source_profile=source_profile
        )
        if score is None:
            continue
        vendor = (_first_str(candidate, "vendor") or "Other").strip()
        summary = _summary_from_row(row)
        if summary is None or not _is_active_status(summary.status):
            continue
        by_vendor.setdefault(vendor, []).append((score, summary))
        brand_logo = (row.get("brand_logo") or "").strip()
        if brand_logo and vendor not in brand_logos:
            brand_logos[vendor] = brand_logo

    brands: list[ShopifyCategoryBrandGroup] = []
    for vendor, scored in by_vendor.items():
        scored.sort(key=lambda item: (-item[0], item[1].title or ""))
        products = [item for _, item in scored[:per_brand_limit]]
        if not products:
            continue
        brands.append(
            ShopifyCategoryBrandGroup(
                vendor=vendor,
                logo=brand_logos.get(vendor) or None,
                products=products,
            )
        )

    current_vendor_lower = (current_vendor or "").lower()
    brands.sort(
        key=lambda item: (
            0 if current_vendor_lower and item.vendor.lower() == current_vendor_lower else 1,
            -len(item.products),
            item.vendor.lower(),
        )
    )
    return ShopifySameCategoryByBrandResponse(
        product_id=_shopify_id(product_id),
        category=category,
        current_vendor=current_vendor,
        match_keywords=match_keywords,
        brands=brands,
    )


def _to_slim_bought_together(
    items: list[ShopifyProductRecommendation],
) -> list[ShopifyPublicProductRef]:
    refs: list[ShopifyPublicProductRef] = []
    for item in items:
        ref = _active_public_ref(
            item.product.id,
            item.product.handle,
            item.product.status,
        )
        if ref is not None:
            refs.append(ref)
    return refs


def _to_slim_similar(
    similar: ShopifySameCategoryByBrandResponse,
) -> ShopifyPublicSimilarProducts:
    filtered = _filter_active_similar(similar)
    return ShopifyPublicSimilarProducts(
        product_id=filtered.product_id,
        current_vendor=filtered.current_vendor,
        brands=[
            ShopifyPublicBrandGroup(
                vendor=brand.vendor,
                logo=brand.logo,
                products=[
                    ShopifyPublicProductRef(
                        id=product.id,
                        handle=product.handle,
                        status=product.status,
                    )
                    for product in brand.products
                ],
            )
            for brand in filtered.brands
        ],
    )


def _matchups(product_id: str, *, limit: int) -> ShopifyPublicMatchups:
    node_id = _node_id(product_id)
    with neo4j_client.session() as session:
        rows = session.run(
            """
            MATCH (p:ProductGraphNode {id:$id})-[:MATCHES_COMPONENT]->(comp:ProductGraphNode)
            WHERE comp.type IN ['outdoor', 'coil', 'furnace']
            WITH p, collect(DISTINCT comp) AS comps
            WITH p, comps,
                 head([
                   c IN comps WHERE c.type = 'outdoor'
                   | coalesce(c.model, c.label, c.id)
                 ]) AS outdoor_model
            UNWIND comps AS comp
            MATCH (other:ProductGraphNode)-[:MATCHES_COMPONENT]->(comp)
            WHERE other.type = 'product'
              AND other.id <> p.id
              AND other.shopify_id IS NOT NULL
              AND toLower(trim(coalesce(other.status, ''))) = 'active'
            WITH outdoor_model, other, count(DISTINCT comp) AS shared
            RETURN toString(other.shopify_id) AS id,
                   other.handle AS handle,
                   other.status AS status,
                   shared,
                   outdoor_model
            ORDER BY shared DESC, other.handle
            LIMIT $limit
            """,
            id=node_id,
            limit=limit,
        ).data()

    query = ""
    refs: list[ShopifyPublicProductRef] = []
    seen: set[str] = set()
    for row in rows:
        if not query and row.get("outdoor_model"):
            query = str(row["outdoor_model"])
        ref = _ref(row.get("id"), row.get("handle"), row.get("status"))
        if ref is None or ref.id in seen or not _is_active_status(ref.status):
            continue
        seen.add(ref.id)
        refs.append(ref)

    return ShopifyPublicMatchups(query=query, similar_matchups=refs)


def get_shopify_recommendations(
    product_id: str,
    *,
    full: bool = False,
    similar_products_per_brand: int = 8,
    matchups_limit: int = 25,
) -> ShopifyRecommendationsResponse:
    """Load Shopify recommendations from ProductGraphNode.

    full=False → slim id/handle refs (+ brand logo, graph matchups) for public API.
    full=True → full product card summaries for the admin UI / chat (also includes
    the same matchups block as the public API).
    bought_together always keeps one accessory per option-set element label (category).
    """
    _ensure_connected()
    ensure_product_graph_indexes()

    source_row = _fetch_product(product_id)
    if source_row is None:
        raise KeyError(product_id)

    source_id = str(source_row.get("id") or _shopify_id(product_id))
    source_ref = ShopifyPublicProductRef(
        id=source_id,
        handle=source_row.get("handle"),
        status=_status_value(source_row.get("status")),
    )

    workers = 3
    with ThreadPoolExecutor(max_workers=workers) as executor:
        fut_bought = executor.submit(
            _bought_together_summaries,
            source_id,
            one_per_category=True,
        )
        fut_similar = executor.submit(
            _similar_products,
            source_id,
            source_row,
            per_brand_limit=similar_products_per_brand,
        )
        fut_matchups = executor.submit(_matchups, source_id, limit=matchups_limit)
        bought = _filter_active_recommendations(fut_bought.result())
        similar = _filter_active_similar(fut_similar.result())
        matchups = _filter_active_matchups(fut_matchups.result())

    if full:
        return ShopifyUiRecommendationsResponse(
            product_id=source_id,
            bought_together=bought,
            similar_products=similar,
            matchups=matchups,
        )

    if not _is_active_status(source_ref.status):
        raise KeyError(product_id)

    bought_refs = _to_slim_bought_together(bought)
    if bought_refs and all(ref.id != source_ref.id for ref in bought_refs):
        bought_refs = [source_ref, *bought_refs]

    return ShopifyPublicProductResponse(
        product_id=source_id,
        product=source_ref,
        bought_together=bought_refs,
        similar_products=_to_slim_similar(similar),
        matchups=matchups,
    )


def get_public_shopify_recommendations(
    product_id: str,
    *,
    similar_products_per_brand: int = 8,
    matchups_limit: int = 25,
) -> ShopifyPublicProductResponse:
    """Backward-compatible slim wrapper (full=False)."""
    result = get_shopify_recommendations(
        product_id,
        full=False,
        similar_products_per_brand=similar_products_per_brand,
        matchups_limit=matchups_limit,
    )
    assert isinstance(result, ShopifyPublicProductResponse)
    return result


def get_accessories_graph(product_id: str) -> list[ShopifyProductRecommendation]:
    """Option-set HAS_ACCESSORY edges (one accessory per element label)."""
    _ensure_connected()
    ensure_product_graph_indexes()
    return _bought_together_summaries(product_id, one_per_category=True)


def get_similar_products_graph(
    product_id: str,
    *,
    per_brand: int = 8,
) -> ShopifySameCategoryByBrandResponse:
    """Same-category alternatives grouped by brand, including the current vendor."""
    _ensure_connected()
    ensure_product_graph_indexes()
    source_row = _fetch_product(product_id)
    if source_row is None:
        raise KeyError(product_id)
    return _similar_products(
        product_id,
        source_row,
        per_brand_limit=per_brand,
    )


def get_product_matchups_graph(
    product_id: str,
    *,
    limit: int = 25,
) -> ShopifyPublicMatchups:
    """Products sharing MATCHES_COMPONENT outdoor/coil/furnace links."""
    _ensure_connected()
    ensure_product_graph_indexes()
    return _matchups(product_id, limit=limit)


def _lucene_query(raw: str) -> str:
    """Build a Lucene fulltext query with prefix match on the last token."""
    escaped = _LUCENE_SPECIAL_RE.sub(r"\\\1", raw.strip())
    tokens = [token for token in escaped.split() if token]
    if not tokens:
        return escaped
    if len(tokens) == 1:
        return f"{tokens[0]}*"
    return " AND ".join([*tokens[:-1], f"{tokens[-1]}*"])


def _rows_to_ranked_summaries(
    rows: list[dict[str, Any]],
    *,
    limit: int,
) -> list[ShopifyProductSummary]:
    ranked: list[tuple[float, ShopifyProductSummary]] = []
    seen: set[str] = set()
    for row in rows:
        summary = _summary_from_row(row)
        if summary is None or summary.id in seen or not _is_active_status(summary.status):
            continue
        seen.add(summary.id)
        score = float(row.get("score") or 0.0)
        ranked.append((score, summary))
    ranked.sort(key=lambda item: (-item[0], item[1].title or ""))
    return [summary for _, summary in ranked[:limit]]


def search_products_graph(query: str, *, limit: int = 10) -> list[ShopifyProductSummary]:
    """Fast product autocomplete via ProductGraphNode fulltext (+ id / SKU)."""
    normalized = query.strip()
    if len(normalized) < 2:
        return []

    _ensure_connected()
    ensure_product_graph_indexes()
    q = normalized.lower()
    ft = _lucene_query(normalized)
    fetch_limit = max(limit * 3, _SEARCH_CANDIDATE_LIMIT)

    with neo4j_client.session() as session:
        exact_rows = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.shopify_id IS NOT NULL
              AND toLower(trim(coalesce(p.status, ''))) = 'active'
              AND (
                toString(p.shopify_id) = $raw
                OR p.id = $node_id
              )
            OPTIONAL MATCH (p)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
            WITH p, pv
            ORDER BY coalesce(pv.position, 999999)
            WITH p, head(collect(pv)) AS primary_variant
            RETURN toString(p.shopify_id) AS id,
                   p.handle AS handle,
                   p.title AS title,
                   p.vendor AS vendor,
                   p.product_type AS product_type,
                   p.status AS status,
                   p.image_url AS image_url,
                   primary_variant.sku AS sku,
                   toString(primary_variant.price) AS price,
                   1000.0 AS score
            LIMIT $limit
            """,
            raw=normalized,
            node_id=_node_id(normalized),
            limit=limit,
        ).data()

        try:
            ft_rows = session.run(
                """
                CALL db.index.fulltext.queryNodes('product_graph_ft_search', $ft)
                YIELD node, score
                WHERE node.type = 'product'
                  AND node.shopify_id IS NOT NULL
                  AND toLower(trim(coalesce(node.status, ''))) = 'active'
                WITH node AS p, score
                OPTIONAL MATCH (p)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
                WITH p, score, pv
                ORDER BY coalesce(pv.position, 999999)
                WITH p, score, head(collect(pv)) AS primary_variant
                RETURN toString(p.shopify_id) AS id,
                       p.handle AS handle,
                       p.title AS title,
                       p.vendor AS vendor,
                       p.product_type AS product_type,
                       p.status AS status,
                       p.image_url AS image_url,
                       primary_variant.sku AS sku,
                       toString(primary_variant.price) AS price,
                       score
                ORDER BY score DESC
                LIMIT $limit
                """,
                ft=ft,
                limit=fetch_limit,
            ).data()
        except Exception:
            # Index may still be building; fall back to bounded CONTAINS.
            ft_rows = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.shopify_id IS NOT NULL
                  AND toLower(trim(coalesce(p.status, ''))) = 'active'
                  AND (
                    toLower(coalesce(p.title, '')) CONTAINS $q
                    OR toLower(coalesce(p.handle, '')) CONTAINS $q
                    OR toLower(coalesce(p.vendor, '')) CONTAINS $q
                    OR toLower(coalesce(p.product_type, '')) CONTAINS $q
                    OR toLower(coalesce(p.tags, '')) CONTAINS $q
                    OR toLower(coalesce(p.model, '')) CONTAINS $q
                  )
                WITH p LIMIT $limit
                OPTIONAL MATCH (p)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
                WITH p, pv
                ORDER BY coalesce(pv.position, 999999)
                WITH p, head(collect(pv)) AS primary_variant
                RETURN toString(p.shopify_id) AS id,
                       p.handle AS handle,
                       p.title AS title,
                       p.vendor AS vendor,
                       p.product_type AS product_type,
                       p.status AS status,
                       p.image_url AS image_url,
                       primary_variant.sku AS sku,
                       toString(primary_variant.price) AS price,
                       1.0 AS score
                LIMIT $limit
                """,
                q=q,
                limit=fetch_limit,
            ).data()

        sku_rows = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})-[:HAS_VARIANT]->(v:ProductGraphNode {type:'variant'})
            WHERE p.shopify_id IS NOT NULL
              AND toLower(trim(coalesce(p.status, ''))) = 'active'
              AND toLower(coalesce(v.sku, '')) CONTAINS $q
            WITH p,
                 max(
                   CASE
                     WHEN toLower(coalesce(v.sku, '')) = $q THEN 900.0
                     WHEN toLower(coalesce(v.sku, '')) STARTS WITH $q THEN 800.0
                     ELSE 700.0
                   END
                 ) AS score
            ORDER BY score DESC
            LIMIT $limit
            OPTIONAL MATCH (p)-[:HAS_VARIANT]->(pv:ProductGraphNode {type:'variant'})
            WITH p, score, pv
            ORDER BY coalesce(pv.position, 999999)
            WITH p, score, head(collect(pv)) AS primary_variant
            RETURN toString(p.shopify_id) AS id,
                   p.handle AS handle,
                   p.title AS title,
                   p.vendor AS vendor,
                   p.product_type AS product_type,
                   p.status AS status,
                   p.image_url AS image_url,
                   primary_variant.sku AS sku,
                   toString(primary_variant.price) AS price,
                   score
            ORDER BY score DESC
            LIMIT $limit
            """,
            q=q,
            limit=fetch_limit,
        ).data()

    return _rows_to_ranked_summaries(
        [*exact_rows, *sku_rows, *ft_rows],
        limit=limit,
    )

