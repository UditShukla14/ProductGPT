"""Option-set accessories → ProductGraphNode HAS_ACCESSORY edges.

Active option sets declare catalog accessories via `options[].linked_product`.
Those replace order co-purchase for the Shopify "bought with" recommendations.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable

from app.knowledge_graph.neo4j_client import neo4j_client
from app.shopify.storage import load_all_records

logger = logging.getLogger(__name__)

_GID_PRODUCT_RE = re.compile(r"gid://shopify/Product/(\d+)", re.I)
BATCH_SIZE = 500

_SCHEMA_QUERIES = (
    "CREATE INDEX product_graph_node_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.id)",
    "CREATE INDEX product_graph_node_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.type)",
    "CREATE INDEX product_graph_shopify_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.shopify_id)",
)


@dataclass(frozen=True)
class AccessoryEdge:
    host_product_id: str
    accessory_product_id: str
    option_set_id: str
    option_set_name: str
    element_label: str
    option_value: str


def normalize_product_id(value: Any) -> str | None:
    """Normalize Shopify product GID or numeric id to a bare numeric string."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = _GID_PRODUCT_RE.fullmatch(text) or _GID_PRODUCT_RE.search(text)
    if match:
        return match.group(1)
    if text.startswith("product:"):
        text = text.split(":", 1)[1].strip()
    if text.isdigit():
        return text
    return text or None


def _first_str(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def is_active_option_set(option_set: dict[str, Any]) -> bool:
    status = (_first_str(option_set, "status") or "").strip().lower()
    return status == "active"


def extract_host_product_ids(option_set: dict[str, Any]) -> set[str]:
    hosts: set[str] = set()
    targets = option_set.get("target_product_ids")
    if isinstance(targets, list):
        for raw in targets:
            product_id = normalize_product_id(raw)
            if product_id:
                hosts.add(product_id)

    combinations = option_set.get("combinations")
    if isinstance(combinations, list):
        for combo in combinations:
            if not isinstance(combo, dict):
                continue
            redirect = combo.get("redirect_product")
            if not isinstance(redirect, dict):
                continue
            product_id = normalize_product_id(redirect.get("product_id"))
            if product_id:
                hosts.add(product_id)
    return hosts


def extract_accessory_edges(option_set: dict[str, Any]) -> list[AccessoryEdge]:
    """Build host→accessory edges from linked_product options on an Active set."""
    if not is_active_option_set(option_set):
        return []

    option_set_id = _first_str(option_set, "id", "uuid") or ""
    option_set_name = _first_str(option_set, "name") or option_set_id
    hosts = extract_host_product_ids(option_set)
    if not hosts:
        return []

    edges: list[AccessoryEdge] = []
    seen: set[tuple[str, str, str]] = set()
    elements = option_set.get("elements")
    if not isinstance(elements, list):
        return []

    for element in elements:
        if not isinstance(element, dict):
            continue
        element_label = _first_str(element, "label") or "Accessory"
        options = element.get("options")
        if not isinstance(options, list):
            continue
        for option in options:
            if not isinstance(option, dict):
                continue
            linked = option.get("linked_product")
            if not isinstance(linked, dict):
                continue
            accessory_id = normalize_product_id(linked.get("product_id"))
            if not accessory_id:
                continue
            option_value = _first_str(option, "value") or accessory_id
            for host_id in hosts:
                if host_id == accessory_id:
                    continue
                key = (host_id, accessory_id, element_label)
                if key in seen:
                    continue
                seen.add(key)
                edges.append(
                    AccessoryEdge(
                        host_product_id=host_id,
                        accessory_product_id=accessory_id,
                        option_set_id=option_set_id,
                        option_set_name=option_set_name,
                        element_label=element_label,
                        option_value=option_value,
                    )
                )
    return edges


def collect_accessory_edges(
    option_sets: list[dict[str, Any]] | None = None,
) -> list[AccessoryEdge]:
    records = option_sets if option_sets is not None else load_all_records("option_sets")
    edges: list[AccessoryEdge] = []
    for option_set in records:
        edges.extend(extract_accessory_edges(option_set))
    return edges


def accessories_for_product(
    product_id: str,
    *,
    limit: int | None = None,
    option_sets: list[dict[str, Any]] | None = None,
) -> list[AccessoryEdge]:
    """Return unique accessory edges for a host product from Active option sets."""
    host_id = normalize_product_id(product_id)
    if not host_id:
        return []

    by_accessory: dict[str, AccessoryEdge] = {}
    for edge in collect_accessory_edges(option_sets):
        if edge.host_product_id != host_id:
            continue
        if edge.accessory_product_id not in by_accessory:
            by_accessory[edge.accessory_product_id] = edge

    edges = list(by_accessory.values())
    if limit is None:
        return edges
    return edges[:limit]


def _ensure_connected() -> bool:
    if not neo4j_client.enabled:
        return False
    if not neo4j_client.is_connected and not neo4j_client.connect():
        return False
    return True


def sync_product_accessories_to_graph(
    option_sets: list[dict[str, Any]] | None = None,
    *,
    on_batch: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Replace ProductGraphNode HAS_ACCESSORY edges from Active option sets.

    Returns counts: edges_extracted, edges_written, hosts_missing, accessories_missing.
    """
    edges = collect_accessory_edges(option_sets)
    logger.info("HAS_ACCESSORY sync starting: %s edges from option sets", len(edges))
    if not _ensure_connected():
        logger.warning(
            "Skipping ProductGraph HAS_ACCESSORY sync: Neo4j unavailable (%s edges extracted)",
            len(edges),
        )
        return {
            "edges_extracted": len(edges),
            "edges_written": 0,
            "hosts_missing": 0,
            "accessories_missing": 0,
        }

    payloads = [
        {
            "host_id": edge.host_product_id,
            "accessory_id": edge.accessory_product_id,
            "option_set_id": edge.option_set_id,
            "option_set_name": edge.option_set_name,
            "label": edge.element_label,
            "option_value": edge.option_value,
        }
        for edge in edges
    ]

    with neo4j_client.session() as session:
        for query in _SCHEMA_QUERIES:
            session.run(query)
        session.run("MATCH ()-[r:HAS_ACCESSORY]->() DELETE r")

        written = 0
        hosts_missing = 0
        accessories_missing = 0
        total_batches = (len(payloads) + BATCH_SIZE - 1) // BATCH_SIZE if payloads else 0
        for batch_index, offset in enumerate(range(0, len(payloads), BATCH_SIZE), start=1):
            batch = payloads[offset : offset + BATCH_SIZE]
            if on_batch is not None:
                on_batch(batch_index, total_batches)
            result = session.run(
                """
                UNWIND $edges AS edge
                OPTIONAL MATCH (host:ProductGraphNode {type:'product'})
                WHERE host.id = 'product:' + edge.host_id
                   OR toString(host.shopify_id) = edge.host_id
                OPTIONAL MATCH (acc:ProductGraphNode {type:'product'})
                WHERE acc.id = 'product:' + edge.accessory_id
                   OR toString(acc.shopify_id) = edge.accessory_id
                WITH edge, host, acc,
                     CASE WHEN host IS NOT NULL AND acc IS NOT NULL THEN 1 ELSE 0 END AS can_write,
                     CASE WHEN host IS NULL THEN 1 ELSE 0 END AS host_miss,
                     CASE WHEN host IS NOT NULL AND acc IS NULL THEN 1 ELSE 0 END AS acc_miss
                FOREACH (_ IN CASE WHEN can_write = 1 THEN [1] ELSE [] END |
                    MERGE (host)-[r:HAS_ACCESSORY]->(acc)
                    SET r.option_set_id = edge.option_set_id,
                        r.option_set_name = edge.option_set_name,
                        r.label = edge.label,
                        r.option_value = edge.option_value
                )
                RETURN sum(can_write) AS written,
                       sum(host_miss) AS hosts_missing,
                       sum(acc_miss) AS accessories_missing
                """,
                edges=batch,
            ).single()
            if result is not None:
                written += int(result["written"] or 0)
                hosts_missing += int(result["hosts_missing"] or 0)
                accessories_missing += int(result["accessories_missing"] or 0)

    logger.info(
        "Synced HAS_ACCESSORY: extracted=%s written=%s hosts_missing=%s accessories_missing=%s",
        len(edges),
        written,
        hosts_missing,
        accessories_missing,
    )
    return {
        "edges_extracted": len(edges),
        "edges_written": written,
        "hosts_missing": hosts_missing,
        "accessories_missing": accessories_missing,
    }


def accessory_index_by_host(
    option_sets: list[dict[str, Any]] | None = None,
) -> dict[str, list[AccessoryEdge]]:
    """Map host product id → accessory edges (first label wins per accessory)."""
    index: dict[str, list[AccessoryEdge]] = defaultdict(list)
    seen: dict[str, set[str]] = defaultdict(set)
    for edge in collect_accessory_edges(option_sets):
        if edge.accessory_product_id in seen[edge.host_product_id]:
            continue
        seen[edge.host_product_id].add(edge.accessory_product_id)
        index[edge.host_product_id].append(edge)
    return dict(index)
