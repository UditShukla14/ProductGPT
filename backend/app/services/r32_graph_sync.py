"""MERGE allowlisted R-32 engineering specs onto ProductGraphNode by SKU."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.knowledge_graph.neo4j_client import neo4j_client
from app.models.engineering_product import EngineeringProduct
from app.services.r32_graph_specs import (
    extract_r32_specs_from_product,
    split_gap_fill_and_always,
)

logger = logging.getLogger(__name__)

BATCH_SIZE = 200

_SCHEMA_QUERIES = (
    "CREATE INDEX product_graph_node_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.id)",
    "CREATE INDEX product_graph_node_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.type)",
    "CREATE INDEX product_graph_sku IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.sku)",
)


def _ensure_connected() -> bool:
    if neo4j_client.is_connected:
        return True
    return bool(neo4j_client.enabled and neo4j_client.connect())


def _payloads_from_db(db: Session) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for product in db.query(EngineeringProduct).all():
        sku = (product.sku or "").strip().upper()
        if not sku:
            continue
        specs = extract_r32_specs_from_product(sku=product.sku, raw_json=product.raw_json)
        if not specs:
            continue
        gap, always = split_gap_fill_and_always(specs)
        payloads.append(
            {
                "sku": sku,
                "gap": gap,
                "always": always,
            }
        )
    return payloads


def sync_r32_specs_to_graph(db: Session) -> dict[str, int]:
    """Fill ProductGraphNode product + HVAC component props from engineering_products.

    Matching:
    - Shopify products via variant.sku or product.model
    - HVAC outdoor/coil/furnace nodes via model/label

    Overlapping Shopify metafield keys are gap-filled only (coalesce).
    R32-only classification keys are always set when present.

    Returns counts: rows, products_updated, components_updated, unmatched.
    """
    payloads = _payloads_from_db(db)
    if not payloads:
        return {
            "rows": 0,
            "products_updated": 0,
            "components_updated": 0,
            "unmatched": 0,
        }

    if not _ensure_connected():
        logger.warning(
            "Skipping R32 ProductGraph spec sync: Neo4j unavailable (%s rows)",
            len(payloads),
        )
        return {
            "rows": len(payloads),
            "products_updated": 0,
            "components_updated": 0,
            "unmatched": len(payloads),
        }

    products_updated = 0
    components_updated = 0
    unmatched = 0

    with neo4j_client.session() as session:
        for query in _SCHEMA_QUERIES:
            session.run(query)

        for offset in range(0, len(payloads), BATCH_SIZE):
            batch = payloads[offset : offset + BATCH_SIZE]
            result = session.run(
                """
                UNWIND $rows AS row
                OPTIONAL MATCH (v:ProductGraphNode {type:'variant'})
                WHERE toUpper(coalesce(v.sku, '')) = row.sku
                OPTIONAL MATCH (v)<-[:HAS_VARIANT]-(p_via_variant:ProductGraphNode {type:'product'})
                OPTIONAL MATCH (p_via_model:ProductGraphNode {type:'product'})
                WHERE toUpper(coalesce(p_via_model.model, '')) = row.sku
                   OR toUpper(coalesce(p_via_model.sku, '')) = row.sku
                WITH row, coalesce(p_via_variant, p_via_model) AS product
                OPTIONAL MATCH (comp:ProductGraphNode)
                WHERE comp.type IN ['outdoor', 'coil', 'furnace']
                  AND (
                    toUpper(coalesce(comp.model, '')) = row.sku
                    OR toUpper(coalesce(comp.label, '')) = row.sku
                  )
                WITH row, product, collect(DISTINCT comp) AS comps
                FOREACH (_ IN CASE WHEN product IS NOT NULL THEN [1] ELSE [] END |
                    SET product += row.always,
                        product.btu = coalesce(product.btu, row.gap.btu),
                        product.afue = coalesce(product.afue, row.gap.afue),
                        product.seer = coalesce(product.seer, row.gap.seer),
                        product.eer = coalesce(product.eer, row.gap.eer),
                        product.hspf = coalesce(product.hspf, row.gap.hspf),
                        product.function_category = coalesce(
                            product.function_category, row.gap.function_category
                        ),
                        product.refrigerant = coalesce(product.refrigerant, row.gap.refrigerant),
                        product.voltage = coalesce(product.voltage, row.gap.voltage),
                        product.phase = coalesce(product.phase, row.gap.phase),
                        product.frequency = coalesce(product.frequency, row.gap.frequency),
                        product.min_circuit_amps = coalesce(
                            product.min_circuit_amps, row.gap.min_circuit_amps
                        ),
                        product.max_overcurrent_protection = coalesce(
                            product.max_overcurrent_protection,
                            row.gap.max_overcurrent_protection
                        ),
                        product.stages = coalesce(product.stages, row.gap.stages),
                        product.motor_type = coalesce(product.motor_type, row.gap.motor_type),
                        product.airflow = coalesce(product.airflow, row.gap.airflow),
                        product.width = coalesce(product.width, row.gap.width),
                        product.height = coalesce(product.height, row.gap.height),
                        product.depth = coalesce(product.depth, row.gap.depth),
                        product.model = coalesce(product.model, row.gap.model)
                )
                FOREACH (comp IN comps |
                    SET comp += row.always,
                        comp.btu = coalesce(comp.btu, row.gap.btu),
                        comp.afue = coalesce(comp.afue, row.gap.afue),
                        comp.seer = coalesce(comp.seer, row.gap.seer),
                        comp.eer = coalesce(comp.eer, row.gap.eer),
                        comp.hspf = coalesce(comp.hspf, row.gap.hspf),
                        comp.function_category = coalesce(
                            comp.function_category, row.gap.function_category
                        ),
                        comp.refrigerant = coalesce(comp.refrigerant, row.gap.refrigerant),
                        comp.voltage = coalesce(comp.voltage, row.gap.voltage),
                        comp.phase = coalesce(comp.phase, row.gap.phase),
                        comp.frequency = coalesce(comp.frequency, row.gap.frequency),
                        comp.min_circuit_amps = coalesce(
                            comp.min_circuit_amps, row.gap.min_circuit_amps
                        ),
                        comp.max_overcurrent_protection = coalesce(
                            comp.max_overcurrent_protection,
                            row.gap.max_overcurrent_protection
                        ),
                        comp.stages = coalesce(comp.stages, row.gap.stages),
                        comp.motor_type = coalesce(comp.motor_type, row.gap.motor_type),
                        comp.airflow = coalesce(comp.airflow, row.gap.airflow),
                        comp.width = coalesce(comp.width, row.gap.width),
                        comp.height = coalesce(comp.height, row.gap.height),
                        comp.depth = coalesce(comp.depth, row.gap.depth),
                        comp.model = coalesce(comp.model, row.gap.model)
                )
                RETURN
                    sum(CASE WHEN product IS NOT NULL THEN 1 ELSE 0 END) AS products_updated,
                    sum(size(comps)) AS components_updated,
                    sum(
                        CASE
                            WHEN product IS NULL AND size(comps) = 0 THEN 1
                            ELSE 0
                        END
                    ) AS unmatched
                """,
                rows=batch,
            ).single()
            if result is not None:
                products_updated += int(result["products_updated"] or 0)
                components_updated += int(result["components_updated"] or 0)
                unmatched += int(result["unmatched"] or 0)

    logger.info(
        "Synced R32 specs to ProductGraph: rows=%s products=%s components=%s unmatched=%s",
        len(payloads),
        products_updated,
        components_updated,
        unmatched,
    )
    return {
        "rows": len(payloads),
        "products_updated": products_updated,
        "components_updated": components_updated,
        "unmatched": unmatched,
    }
