"""Unified HVAC + Shopify Neo4j graph.

Both sources use the same ProductGraphNode label.  Source-specific nodes keep
their original ids and types, while model/SKU links connect sellable Shopify
records to AHRI components.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from sqlalchemy.orm import Session

from app.knowledge_graph.builder import extract_graph_elements as extract_hvac_elements
from app.knowledge_graph.neo4j_client import neo4j_client
from app.models.hvac_system import HvacSystem
from app.services.product_images import load_sku_image_map

# Small batches keep each Neo4j write transaction under db.memory.transaction.total.max
# on the 4 GB prod droplet (1 G heap → ~715 MiB default tx cap).
BATCH_SIZE = 200
DELETE_BATCH_SIZE = 2_000
GRAPH_LABEL = "ProductGraphNode"
MATCH_REL = "MATCHES_COMPONENT"
BRAND_REL = "MADE_BY"
MODEL_TOKEN_RE = re.compile(r"[A-Z0-9][A-Z0-9._/-]{2,}", re.IGNORECASE)

BRAND_LOGOS: dict[str, str] = {
    "Amana": "https://www.acunitsforless.com/cdn/shop/collections/amana-collection-logo.jpg?v=1773930573",
    "CARRO": "https://www.acunitsforless.com/cdn/shop/collections/carro-collection-logo.png?v=1773850394",
    "Daikin": "https://www.acunitsforless.com/cdn/shop/collections/daikin-collection-logo.png?v=1773848347",
    "GE": "https://www.acunitsforless.com/cdn/shop/collections/ge-collection-logo_505aeadb-107d-4b6e-b0b7-c13e35db8d6e.png?v=1773850058",
    "GE Hotpoint": "https://www.acunitsforless.com/cdn/shop/collections/hotpoint-collection-logo_f517f942-3702-4522-a006-29b71c99f961.png?v=1773849585",
    "Goodman": "https://www.acunitsforless.com/cdn/shop/collections/goodman-498085.png?v=1773839390",
    "LG": "https://www.acunitsforless.com/cdn/shop/collections/LG_Logo.webp?v=1779120638",
    "Mitsubishi": "https://www.acunitsforless.com/cdn/shop/collections/mitsubishi-collection-logo.png?v=1773848571",
    "MR COOL": "https://www.acunitsforless.com/cdn/shop/collections/mrcool-collection-logo.png?v=1773839968",
    "Pioneer": "https://www.acunitsforless.com/cdn/shop/collections/pioneer-collection-logo.png?v=1773930540",
    "Trane": "https://www.acunitsforless.com/cdn/shop/collections/trane-collection-logo.png?v=1774009341",
    "Voltas": "https://www.acunitsforless.com/cdn/shop/collections/voltas_logo.webp?v=1781878297",
    "Wrangler": "https://www.acunitsforless.com/cdn/shop/collections/wrangler-collection-logo.png?v=1773839786",
    "ZERO": "https://www.acunitsforless.com/cdn/shop/collections/zero-collection-logo.png?v=1773840471",
}

_BRAND_ALIASES = {
    "mrcool": "MR COOL",
    "mr cool": "MR COOL",
    "hotpoint": "GE Hotpoint",
    "gehotpoint": "GE Hotpoint",
}


def _brand_name(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    key = re.sub(r"[^a-z0-9]+", "", raw.lower())
    if key in _BRAND_ALIASES:
        return _BRAND_ALIASES[key]
    for canonical in BRAND_LOGOS:
        canonical_key = re.sub(r"[^a-z0-9]+", "", canonical.lower())
        if key == canonical_key:
            return canonical
    return raw


def _flatten(properties: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in properties.items():
        if value is None:
            continue
        result[key] = value if isinstance(value, (str, int, float, bool)) else str(value)
    return result


def _model_tokens(value: Any) -> set[str]:
    return {match.group(0).strip().upper() for match in MODEL_TOKEN_RE.finditer(str(value or ""))}


def _build_unified_records(db: Session) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    # Imported lazily because app.shopify's package exports service objects that
    # themselves reference the graph stores.
    from app.shopify.graph.builder import (
        extract_graph_elements as extract_shopify_elements,
        load_shopify_graph_inputs,
    )

    systems = db.query(HvacSystem).all()
    hvac_nodes, hvac_edges = extract_hvac_elements(
        systems,
        model_images=load_sku_image_map(db),
    )
    products, customers, orders = load_shopify_graph_inputs()
    shopify_nodes, shopify_edges = extract_shopify_elements(products, customers, orders)

    node_records: dict[str, dict[str, Any]] = {}
    for node in hvac_nodes:
        node_records[node.id] = {
            "id": node.id,
            "label": node.label,
            "type": node.type,
            "source_domain": "hvac",
            "props": _flatten(node.properties),
        }
    for node in shopify_nodes:
        record = node_records.get(node.id)
        if record is None:
            node_records[node.id] = {
                "id": node.id,
                "label": node.label,
                "type": node.type,
                "source_domain": "shopify",
                "props": _flatten(node.properties),
            }
        else:
            # Shopify order payloads can enrich a product/variant already seen
            # in the product catalog. Preserve the canonical source/type.
            record["props"].update(_flatten(node.properties))

    # Always create the supplied brand catalog nodes, even before a brand has
    # any synced products. This makes logo lookup deterministic.
    for name, image_url in BRAND_LOGOS.items():
        brand_id = f"brand:{name.lower().replace(' ', '-') }"
        node_records[brand_id] = {
            "id": brand_id,
            "label": name,
            "type": "brand",
            "source_domain": "catalog",
            "props": {"name": name, "image_url": image_url},
        }

    edges: dict[tuple[str, str, str], dict[str, str]] = {}
    for edge in [*hvac_edges, *shopify_edges]:
        edges[(edge.source, edge.target, edge.type)] = {
            "source": edge.source,
            "target": edge.target,
            "type": edge.type.upper(),
        }

    def add_brand_edge(node_id: str, brand: str | None) -> None:
        canonical = _brand_name(brand)
        if not canonical or canonical not in BRAND_LOGOS:
            return
        brand_id = f"brand:{canonical.lower().replace(' ', '-') }"
        edges[(node_id, brand_id, BRAND_REL)] = {
            "source": node_id,
            "target": brand_id,
            "type": BRAND_REL,
        }

    # Goodman is the source brand for the AHRI workbook currently ingested.
    for node in hvac_nodes:
        if node.type in {"certification", "outdoor", "coil", "furnace", "accessory"}:
            add_brand_edge(node.id, "Goodman")

    product_vendor_by_id = {
        node.id: _brand_name(node.properties.get("vendor"))
        for node in shopify_nodes
        if node.type == "product"
    }
    for node in shopify_nodes:
        brand = _brand_name(node.properties.get("vendor"))
        if node.type == "variant":
            brand = brand or product_vendor_by_id.get(
                f"product:{node.properties.get('product_id')}"
            )
        if node.type in {"product", "variant"}:
            add_brand_edge(node.id, brand)

    component_by_model: dict[str, str] = {}
    for node in hvac_nodes:
        if node.type in {"outdoor", "coil", "furnace"}:
            component_by_model[node.label.strip().upper()] = node.id

    for node in shopify_nodes:
        if node.type not in {"product", "variant"}:
            continue
        text = " ".join(
            str(node.properties.get(key) or "")
            for key in ("sku", "title", "tags", "description")
        )
        for token in _model_tokens(text):
            component_id = component_by_model.get(token)
            if component_id:
                edges[(node.id, component_id, MATCH_REL)] = {
                    "source": node.id,
                    "target": component_id,
                    "type": MATCH_REL,
                }

    return list(node_records.values()), list(edges.values())


class UnifiedNeo4jGraphStore:
    def __init__(self) -> None:
        self._ready = False

    @staticmethod
    def _delete_nodes_by_label(label: str, *, batch_size: int = DELETE_BATCH_SIZE) -> None:
        """Delete nodes in small transactions to avoid MemoryPoolOutOfMemoryError."""
        while True:
            with neo4j_client.session() as session:
                result = session.run(
                    f"""
                    MATCH (n:{label})
                    WITH n LIMIT $limit
                    DETACH DELETE n
                    RETURN count(*) AS deleted
                    """,
                    limit=batch_size,
                ).single()
            deleted = int(result["deleted"]) if result else 0
            if deleted == 0:
                break

    @staticmethod
    def _run_batched(session_query: str, rows: list[dict[str, Any]], *, param_key: str = "rows") -> None:
        for offset in range(0, len(rows), BATCH_SIZE):
            batch = rows[offset : offset + BATCH_SIZE]
            with neo4j_client.session() as session:
                session.run(session_query, **{param_key: batch})

    def is_ready(self) -> bool:
        return neo4j_client.is_connected and self._ready

    def ensure_schema(self) -> None:
        with neo4j_client.session() as session:
            session.run(
                f"CREATE CONSTRAINT product_graph_node_id IF NOT EXISTS "
                f"FOR (n:{GRAPH_LABEL}) REQUIRE n.id IS UNIQUE"
            )
            session.run(
                f"CREATE INDEX product_graph_node_type IF NOT EXISTS "
                f"FOR (n:{GRAPH_LABEL}) ON (n.type)"
            )
            session.run(
                f"CREATE INDEX product_graph_node_source IF NOT EXISTS "
                f"FOR (n:{GRAPH_LABEL}) ON (n.source_domain)"
            )

    def rebuild(self, db: Session) -> dict[str, Any]:
        self._ready = False
        nodes, edges = _build_unified_records(db)
        self.ensure_schema()

        for legacy_label in ("GraphNode", "ShopifyNode", GRAPH_LABEL):
            self._delete_nodes_by_label(legacy_label)

        node_query = f"""
        UNWIND $rows AS row
        MERGE (n:{GRAPH_LABEL} {{id: row.id}})
        SET n.label = row.label, n.type = row.type,
            n.source_domain = row.source_domain, n += row.props
        """
        self._run_batched(node_query, nodes)

        for edge_type in sorted({edge["type"] for edge in edges}):
            typed = [edge for edge in edges if edge["type"] == edge_type]
            edge_query = f"""
            UNWIND $rows AS row
            MATCH (source:{GRAPH_LABEL} {{id: row.source}})
            MATCH (target:{GRAPH_LABEL} {{id: row.target}})
            MERGE (source)-[:{edge_type}]->(target)
            """
            self._run_batched(edge_query, typed)

        stats = self.stats()
        self._ready = True
        return stats

    def stats(self) -> dict[str, Any]:
        with neo4j_client.session() as session:
            node_rows = session.run(
                f"MATCH (n:{GRAPH_LABEL}) RETURN n.type AS type, count(*) AS count"
            ).data()
            edge_rows = session.run(
                f"MATCH (:{GRAPH_LABEL})-[r]->(:{GRAPH_LABEL}) "
                "RETURN type(r) AS type, count(*) AS count"
            ).data()
        nodes_by_type = {row["type"]: row["count"] for row in node_rows}
        edges_by_type = {row["type"].lower(): row["count"] for row in edge_rows}
        return {
            "node_count": sum(nodes_by_type.values()),
            "edge_count": sum(row["count"] for row in edge_rows),
            "nodes_by_type": nodes_by_type,
            "edges_by_type": edges_by_type,
            "certification_count": nodes_by_type.get("certification", 0),
            "component_count": sum(nodes_by_type.get(t, 0) for t in ("outdoor", "coil", "furnace")),
            "product_count": nodes_by_type.get("product", 0),
            "customer_count": nodes_by_type.get("customer", 0),
            "order_count": nodes_by_type.get("order", 0),
        }

    def products_bought_together(self, product_id: str, limit: int) -> list[tuple[str, int]]:
        with neo4j_client.session() as session:
            rows = session.run(
                f"""
                MATCH (p:{GRAPH_LABEL} {{type: 'product', shopify_id: $product_id}})
                MATCH (p)<-[:ORDERED_PRODUCT]-(o:{GRAPH_LABEL} {{type: 'order'}})
                MATCH (o)-[:ORDERED_PRODUCT]->(other:{GRAPH_LABEL} {{type: 'product'}})
                WHERE other.shopify_id <> $product_id
                RETURN other.shopify_id AS other_id, count(DISTINCT o) AS order_count
                ORDER BY order_count DESC LIMIT $limit
                """,
                product_id=product_id,
                limit=limit,
            ).data()
        return [(row["other_id"], row["order_count"]) for row in rows]

    def get_brand_images(self, names: list[str]) -> dict[str, str]:
        if not names:
            return {}
        with neo4j_client.session() as session:
            rows = session.run(
                f"""
                MATCH (brand:{GRAPH_LABEL} {{type: 'brand'}})
                WHERE toLower(brand.name) IN [name IN $names | toLower(name)]
                RETURN brand.name AS name, brand.image_url AS image_url
                """,
                names=names,
            ).data()
        return {
            str(row["name"]): str(row["image_url"])
            for row in rows
            if row.get("name") and row.get("image_url")
        }


unified_neo4j_graph_store = UnifiedNeo4jGraphStore()
