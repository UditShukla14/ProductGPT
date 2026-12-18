"""ProductGraphNode notes helpers (HAS_NOTES → type:'notes')."""

from __future__ import annotations

from typing import Any

from app.knowledge_graph.neo4j_client import neo4j_client

BATCH_SIZE = 2_000

# Shared Cypher predicate: Daikin vendor/title + ENTRA in title/handle/tags/type.
ENTRA_MATCH_WHERE = """
(
  toLower(coalesce(p.title, '')) CONTAINS 'daikin'
  OR toLower(coalesce(p.vendor, '')) CONTAINS 'daikin'
)
AND (
  toLower(coalesce(p.title, '')) CONTAINS 'entra'
  OR toLower(coalesce(p.handle, '')) CONTAINS 'entra'
  OR toLower(coalesce(p.tags, '')) CONTAINS 'entra'
  OR toLower(coalesce(p.product_type, '')) CONTAINS 'entra'
)
"""

_SCHEMA_QUERIES = (
    "CREATE INDEX product_graph_node_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.id)",
    "CREATE INDEX product_graph_node_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.type)",
)


class ProductNotesUnavailableError(RuntimeError):
    """Raised when Neo4j ProductGraphNode notes cannot be read/written."""


def _ensure_connected() -> None:
    if not neo4j_client.enabled:
        raise ProductNotesUnavailableError("Neo4j is disabled")
    if not neo4j_client.is_connected and not neo4j_client.connect():
        raise ProductNotesUnavailableError("Neo4j is not available")


def ensure_notes_indexes() -> None:
    _ensure_connected()
    with neo4j_client.session() as session:
        for query in _SCHEMA_QUERIES:
            session.run(query)


def _notes_id_for_product(product_node_id: str) -> str:
    if product_node_id.startswith("notes:"):
        return product_node_id
    return f"notes:{product_node_id}"


def count_daikin_entra_products(*, sample_limit: int = 10) -> dict[str, Any]:
    """Count ProductGraphNode products that match Daikin ENTRA."""
    ensure_notes_indexes()
    with neo4j_client.session() as session:
        total = session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})
            WHERE {ENTRA_MATCH_WHERE}
            RETURN count(p) AS count
            """
        ).single()["count"]
        samples = session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})
            WHERE {ENTRA_MATCH_WHERE}
            RETURN toString(p.shopify_id) AS shopify_id,
                   p.id AS id,
                   p.title AS title,
                   p.vendor AS vendor,
                   p.handle AS handle
            ORDER BY p.title
            LIMIT $limit
            """,
            limit=sample_limit,
        ).data()
        with_notes = session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})-[:HAS_NOTES]->(n:ProductGraphNode {{type:'notes'}})
            WHERE {ENTRA_MATCH_WHERE}
              AND trim(coalesce(n.content, '')) <> ''
            RETURN count(p) AS count
            """
        ).single()["count"]
    return {
        "daikin_entra_count": int(total),
        "already_enriched": int(with_notes),
        "samples": samples,
    }


def ensure_empty_notes_for_all_products() -> dict[str, int]:
    """Create empty notes nodes + HAS_NOTES for every product (keeps existing content)."""
    ensure_notes_indexes()
    with neo4j_client.session() as session:
        product_ids = [
            str(row["id"])
            for row in session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id IS NOT NULL
                RETURN p.id AS id
                """
            )
        ]
        for offset in range(0, len(product_ids), BATCH_SIZE):
            batch = product_ids[offset : offset + BATCH_SIZE]
            session.run(
                """
                UNWIND $ids AS pid
                MATCH (p:ProductGraphNode {id: pid, type: 'product'})
                MERGE (n:ProductGraphNode {id: 'notes:' + pid})
                ON CREATE SET
                  n.type = 'notes',
                  n.label = 'Notes',
                  n.content = '',
                  n.source = ''
                ON MATCH SET
                  n.type = coalesce(n.type, 'notes'),
                  n.label = coalesce(n.label, 'Notes')
                MERGE (p)-[:HAS_NOTES]->(n)
                """,
                ids=batch,
            )
        empty = session.run(
            """
            MATCH (n:ProductGraphNode {type:'notes'})
            WHERE trim(coalesce(n.content, '')) = ''
            RETURN count(n) AS count
            """
        ).single()["count"]
        filled = session.run(
            """
            MATCH (n:ProductGraphNode {type:'notes'})
            WHERE trim(coalesce(n.content, '')) <> ''
            RETURN count(n) AS count
            """
        ).single()["count"]

    return {
        "product_count": len(product_ids),
        "notes_empty": int(empty),
        "notes_filled": int(filled),
    }


def enrich_daikin_entra_notes(content: str, *, source: str = "daikin_entra") -> dict[str, int]:
    """Set notes content on Daikin ENTRA products only (empty notes remain elsewhere)."""
    ensure_notes_indexes()
    text = content.strip()
    if not text:
        raise ValueError("notes content is empty")

    with neo4j_client.session() as session:
        # Ensure ENTRA products have a notes node first.
        session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})
            WHERE {ENTRA_MATCH_WHERE}
            MERGE (n:ProductGraphNode {{id: 'notes:' + p.id}})
            ON CREATE SET n.type = 'notes', n.label = 'Notes', n.content = '', n.source = ''
            MERGE (p)-[:HAS_NOTES]->(n)
            """
        )
        updated = session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})-[:HAS_NOTES]->(n:ProductGraphNode {{type:'notes'}})
            WHERE {ENTRA_MATCH_WHERE}
            SET n.content = $content,
                n.source = $source,
                n.label = 'Notes',
                n.type = 'notes'
            RETURN count(n) AS count
            """,
            content=text,
            source=source,
        ).single()["count"]

    return {"enriched": int(updated)}


def get_product_notes(product_id: str) -> str | None:
    """Return notes content for a Shopify product id, or None if unavailable/empty."""
    cleaned = product_id.strip()
    if not cleaned:
        return None
    node_id = cleaned if cleaned.startswith("product:") else f"product:{cleaned}"
    shopify_id = cleaned.split(":", 1)[1] if cleaned.startswith("product:") else cleaned
    notes_id = _notes_id_for_product(node_id)

    try:
        _ensure_connected()
    except ProductNotesUnavailableError:
        return None

    try:
        with neo4j_client.session() as session:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
                OPTIONAL MATCH (p)-[:HAS_NOTES]->(n:ProductGraphNode {type:'notes'})
                OPTIONAL MATCH (n2:ProductGraphNode {id: $notes_id, type:'notes'})
                RETURN coalesce(n.content, n2.content, '') AS content
                LIMIT 1
                """,
                node_id=node_id,
                shopify_id=shopify_id,
                notes_id=notes_id,
            ).single()
    except Exception:
        return None

    if row is None:
        return None
    content = str(row.get("content") or "").strip()
    return content or None
