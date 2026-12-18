"""ProductGraphNode FAQ helpers (HAS_FAQ → type:'faq') + Claude generation."""

from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from collections.abc import Callable
from typing import Any

import anthropic

from app.config import settings
from app.knowledge_graph.neo4j_client import neo4j_client
from app.services.product_notes import get_product_notes
from app.shopify.catalog import get_product_detail

BATCH_SIZE = 2_000
FAQ_COUNT_MIN = 5
FAQ_COUNT_MAX = 6
FAQ_GENERATION_MAX_TOKENS = 700  # 5-6 short Q&As ≈ 400-550 tokens
FAQ_DESCRIPTION_CHARS = 500
FAQ_NOTES_CHARS = 1200
FAQ_TAG_LIMIT = 8
FAQ_BATCH_CHUNK = 10_000  # Message Batches accept up to 100k requests; keep chunks manageable
FAQ_MIN_DESCRIPTION_CHARS = 40
EXAMPLE_QUESTIONS_TARGET = 4
FAQ_NEO4J_WRITE_CONCURRENCY = 2
FAQ_ENRICH_EXCLUDED_VENDORS: tuple[str, ...] = ("rheem",)

_faq_neo4j_write_semaphore = threading.Semaphore(FAQ_NEO4J_WRITE_CONCURRENCY)

_HEAT_PUMP_MARKERS = (
    "heat pump",
    "heat-pump",
)
_COOLING_ONLY_MARKERS = (
    "air conditioner",
    "condenser",
    "cooling only",
    "cool only",
)
_COOLING_MARKERS = (
    "air conditioner",
    "heat pump",
    "condenser",
    "coil",
    "package",
    "mini split",
    "mini-split",
    "ductless",
    "ptac",
    "vtac",
    "outdoor",
    "split system",
)
_FURNACE_MARKERS = (
    "furnace",
    "air handler",
    "airhandler",
    "blower",
)

_SCHEMA_QUERIES = (
    "CREATE INDEX product_graph_node_id IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.id)",
    "CREATE INDEX product_graph_node_type IF NOT EXISTS FOR (n:ProductGraphNode) ON (n.type)",
)

_SPEC_KEYS = (
    "btu",
    "afue",
    "seer",
    "stages",
    "motor_type",
    "airflow",
    "model",
    "voltage",
    "mca",
    "mop",
    "rating",
    "width",
    "height",
    "depth",
    "refrigerant",
    "warranty_parts",
    "warranty_parts_standard",
    "warranty_unit",
    "warranty_unit_standard",
    "warranty_parts_commercial",
    "warranty_parts_commercial_standard",
    "warranty_parts_multifamily",
    "warranty_parts_multifamily_standard",
    "warranty_unit_commercial",
    "warranty_unit_commercial_standard",
    "warranty_unit_multifamily",
    "warranty_unit_multifamily_standard",
)

_FAQ_SYSTEM_PROMPT = """Write 5-6 customer FAQs for one HVAC product, for homeowners and contractors.
Return ONLY JSON: {"faqs":[{"question":"...","answer":"..."}]}
- Questions are what a buyer or installer actually asks when deciding or installing, in their own words ("Can I swap this in for my old 3-ton?", "Do I need a new line set?"). Never write spec lookups like "What is the SEER2 rating?".
- Keep model numbers and spec values out of the question unless a customer would say them. Put the values in the answer as evidence, then say what it means for the customer.
- Use the customer angles listed after the product data. One FAQ per angle, skip any the data cannot answer, and never repeat the same fact in two answers.
- Answers: 1-2 sentences, 15-45 words. Use only the given data: no invented specs, AHRI numbers or claims.
- No prices or costs. Write inches as "in." never with a " mark."""

# Customer concerns per product family. Each angle is only offered when the product has data to
# answer it (any listed spec key, or "notes"/"description"); empty tuple = always answerable.
_CUSTOMER_ANGLES: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "cooling": (
        ("replacing an existing system: will it work with my current setup", ("btu", "model")),
        ("what home size or tonnage this suits", ("btu",)),
        ("what else I must buy to pair it (indoor coil / air handler / thermostat)", ("model", "notes")),
        ("electrical: breaker, wire size, power supply needed", ("mca", "mop", "voltage")),
        ("refrigerant: what it means for service and existing line set", ("refrigerant",)),
        ("efficiency: what it means for comfort or rebates", ("seer", "stages")),
        ("physical fit: pad size, clearance, weight, placement", ("width", "height", "depth")),
        ("warranty: what is covered and what I must do to qualify", (
            "warranty_parts", "warranty_unit", "warranty_parts_standard")),
        ("noise and comfort: staging, motor, airflow", ("stages", "motor_type", "airflow")),
    ),
    "furnace": (
        ("replacing my old furnace: will it fit my duct and closet", ("width", "height", "depth", "airflow")),
        ("what home size this suits", ("btu",)),
        ("installation orientation: upflow, downflow or horizontal", ("airflow", "notes", "description")),
        ("pairing with an AC or coil for cooling", ("model", "notes")),
        ("efficiency: what the AFUE means for heating bills or rebates", ("afue",)),
        ("comfort: stages and blower motor behaviour", ("stages", "motor_type")),
        ("electrical: power supply and breaker needs", ("mca", "mop", "voltage")),
        ("warranty: what is covered and what I must do to qualify", (
            "warranty_parts", "warranty_unit", "warranty_parts_standard")),
    ),
    "generic": (
        ("what it is used with and who it is for", ()),
        ("compatibility with my existing equipment", ("model", "notes", "description")),
        ("installation: what is involved and what I need", ("notes", "description")),
        ("what is included or sold separately", ("notes", "description")),
        ("warranty: what is covered", ("warranty_parts", "warranty_unit")),
        ("sizing or fit: dimensions, ratings, limits", ("width", "height", "depth", "rating", "btu")),
    ),
}


def select_customer_angles(context: dict[str, Any], *, limit: int = 8) -> list[str]:
    """Data-supported customer angles, rotated per product so sibling SKUs lead differently."""
    specs = context.get("specs") if isinstance(context.get("specs"), dict) else {}
    present = {k for k, v in specs.items() if v not in (None, "", [], {})}
    if str(context.get("notes") or "").strip():
        present.add("notes")
    if len(_clean_text(context.get("description"), 200)) >= FAQ_MIN_DESCRIPTION_CHARS:
        present.add("description")
    family = _product_family(context)
    angles = [
        text
        for text, needs in _CUSTOMER_ANGLES.get(family, _CUSTOMER_ANGLES["generic"])
        if not needs or present.intersection(needs)
    ]
    if not angles:
        return []
    seed = str(context.get("id") or context.get("sku") or context.get("title") or "")
    offset = int(hashlib.md5(seed.encode()).hexdigest(), 16) % len(angles)
    return (angles[offset:] + angles[:offset])[:limit]


# --- token usage / cost tracking (reset at the start of each enrichment job) ---
_usage_lock = threading.Lock()
_usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "requests": 0}

# USD per million tokens (input, output) at standard pricing; Batch API is 50% of this.
_MODEL_PRICES_PER_MTOK: tuple[tuple[str, tuple[float, float]], ...] = (
    ("claude-haiku-4-5", (1.0, 5.0)),
    ("claude-sonnet-4", (3.0, 15.0)),
)
BATCH_DISCOUNT = 0.5


def reset_faq_usage() -> None:
    with _usage_lock:
        _usage.update(input_tokens=0, output_tokens=0, requests=0)


def get_faq_usage() -> dict[str, int]:
    with _usage_lock:
        return dict(_usage)


def _record_usage(usage: Any) -> None:
    if usage is None:
        return
    with _usage_lock:
        _usage["input_tokens"] += int(getattr(usage, "input_tokens", 0) or 0)
        _usage["output_tokens"] += int(getattr(usage, "output_tokens", 0) or 0)
        _usage["requests"] += 1


def estimate_cost_usd(input_tokens: int, output_tokens: int, *, batch: bool = False) -> float | None:
    """Estimated USD cost for the configured model, or None when its price is unknown."""
    model = settings.anthropic_model
    for prefix, (in_price, out_price) in _MODEL_PRICES_PER_MTOK:
        if model.startswith(prefix):
            cost = (input_tokens * in_price + output_tokens * out_price) / 1_000_000
            return cost * BATCH_DISCOUNT if batch else cost
    return None


class ProductFaqUnavailableError(RuntimeError):
    """Raised when Neo4j ProductGraphNode FAQ cannot be read/written."""


def _ensure_connected() -> None:
    if not neo4j_client.enabled:
        raise ProductFaqUnavailableError("Neo4j is disabled")
    if not neo4j_client.is_connected and not neo4j_client.connect():
        raise ProductFaqUnavailableError("Neo4j is not available")


def ensure_faq_indexes() -> None:
    _ensure_connected()
    with neo4j_client.session() as session:
        for query in _SCHEMA_QUERIES:
            session.run(query)


def _faq_id_for_product(product_node_id: str) -> str:
    if product_node_id.startswith("faq:"):
        return product_node_id
    return f"faq:{product_node_id}"


def _normalize_product_ids(product_id: str) -> tuple[str, str]:
    cleaned = product_id.strip()
    node_id = cleaned if cleaned.startswith("product:") else f"product:{cleaned}"
    shopify_id = cleaned.split(":", 1)[1] if cleaned.startswith("product:") else cleaned
    return node_id, shopify_id


def _parse_faq_content(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        text = str(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, dict) and isinstance(parsed.get("faqs"), list):
            items = parsed["faqs"]
        elif isinstance(parsed, list):
            items = parsed
        else:
            return []

    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if question and answer:
            out.append({"question": question, "answer": answer})
    return out


def _serialize_faq_items(items: list[dict[str, str]]) -> str:
    return json.dumps(items, ensure_ascii=False)


def _faq_excluded_vendors_param() -> list[str]:
    return list(FAQ_ENRICH_EXCLUDED_VENDORS)


def _is_vendor_excluded_from_faq(vendor: Any) -> bool:
    normalized = str(vendor or "").strip().casefold()
    return normalized in FAQ_ENRICH_EXCLUDED_VENDORS


def _faq_eligible_product_cypher(*, alias: str = "p") -> str:
    return (
        f"{alias}.id IS NOT NULL "
        f"AND toLower(coalesce({alias}.status, 'active')) <> 'draft' "
        f"AND NOT toLower(toString(coalesce({alias}.vendor, ''))) IN $excluded_vendors"
    )


def count_faq_status(*, sample_limit: int = 10) -> dict[str, Any]:
    """Count products with/without FAQ content and return samples needing enrichment."""
    ensure_faq_indexes()
    eligible = _faq_eligible_product_cypher()
    with neo4j_client.session() as session:
        counts = session.run(
            f"""
            MATCH (p:ProductGraphNode {{type:'product'}})
            WHERE {eligible}
            OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {{type:'faq'}})
            WITH p, f,
              (f IS NOT NULL
               AND trim(coalesce(f.content, '')) <> ''
               AND trim(coalesce(f.content, '')) <> '[]') AS has_faq
            RETURN count(p) AS total,
                   sum(CASE WHEN has_faq THEN 1 ELSE 0 END) AS with_faq
            """,
            excluded_vendors=_faq_excluded_vendors_param(),
        ).single()
        total = int(counts["total"] or 0)
        with_faq = int(counts["with_faq"] or 0)
        samples: list[dict[str, Any]] = []
        if sample_limit > 0:
            samples = session.run(
                f"""
                MATCH (p:ProductGraphNode {{type:'product'}})
                WHERE {eligible}
                OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {{type:'faq'}})
                WITH p, f
                WHERE f IS NULL
                   OR trim(coalesce(f.content, '')) = ''
                   OR trim(coalesce(f.content, '')) = '[]'
                RETURN toString(p.shopify_id) AS shopify_id,
                       p.id AS id,
                       p.title AS title,
                       p.vendor AS vendor
                ORDER BY p.title
                LIMIT $limit
                """,
                excluded_vendors=_faq_excluded_vendors_param(),
                limit=sample_limit,
            ).data()
    return {
        "product_count": int(total),
        "with_faq": int(with_faq),
        "without_faq": max(int(total) - int(with_faq), 0),
        "samples_needing_faq": samples,
    }


def ensure_empty_faq_for_all_products() -> dict[str, int]:
    """Create empty FAQ nodes + HAS_FAQ for every product (keeps existing content)."""
    ensure_faq_indexes()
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
                MERGE (f:ProductGraphNode {id: 'faq:' + pid})
                ON CREATE SET
                  f.type = 'faq',
                  f.label = 'FAQ',
                  f.content = '[]',
                  f.source = ''
                ON MATCH SET
                  f.type = coalesce(f.type, 'faq'),
                  f.label = coalesce(f.label, 'FAQ')
                MERGE (p)-[:HAS_FAQ]->(f)
                """,
                ids=batch,
            )
        empty = session.run(
            """
            MATCH (f:ProductGraphNode {type:'faq'})
            WHERE trim(coalesce(f.content, '')) = ''
               OR trim(coalesce(f.content, '')) = '[]'
            RETURN count(f) AS count
            """
        ).single()["count"]
        filled = session.run(
            """
            MATCH (f:ProductGraphNode {type:'faq'})
            WHERE trim(coalesce(f.content, '')) <> ''
              AND trim(coalesce(f.content, '')) <> '[]'
            RETURN count(f) AS count
            """
        ).single()["count"]

    return {
        "product_count": len(product_ids),
        "faq_empty": int(empty),
        "faq_filled": int(filled),
    }


def product_exists_in_graph(product_id: str) -> bool:
    """Return True if a ProductGraphNode product matches the given Shopify id."""
    cleaned = product_id.strip()
    if not cleaned:
        return False
    node_id, shopify_id = _normalize_product_ids(cleaned)
    try:
        _ensure_connected()
    except ProductFaqUnavailableError:
        return False
    try:
        with neo4j_client.session() as session:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
                RETURN p.id AS id
                LIMIT 1
                """,
                node_id=node_id,
                shopify_id=shopify_id,
            ).single()
        return row is not None
    except Exception:
        return False


def get_product_faq(product_id: str) -> list[dict[str, str]]:
    """Return FAQ items for a Shopify product id, or [] if unavailable/empty."""
    cleaned = product_id.strip()
    if not cleaned:
        return []
    node_id, shopify_id = _normalize_product_ids(cleaned)
    faq_id = _faq_id_for_product(node_id)

    try:
        _ensure_connected()
    except ProductFaqUnavailableError:
        return []

    try:
        with neo4j_client.session() as session:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
                OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {type:'faq'})
                OPTIONAL MATCH (f2:ProductGraphNode {id: $faq_id, type:'faq'})
                RETURN coalesce(f.content, f2.content, '[]') AS content,
                       coalesce(f.source, f2.source, '') AS source
                LIMIT 1
                """,
                node_id=node_id,
                shopify_id=shopify_id,
                faq_id=faq_id,
            ).single()
    except Exception:
        return []

    if row is None:
        return []
    return _parse_faq_content(row.get("content"))


def get_product_faq_meta(product_id: str) -> dict[str, Any]:
    """Return FAQ items plus source/generated_at metadata."""
    cleaned = product_id.strip()
    if not cleaned:
        return {"items": [], "source": None, "generated_at": None}
    node_id, shopify_id = _normalize_product_ids(cleaned)
    faq_id = _faq_id_for_product(node_id)

    try:
        _ensure_connected()
    except ProductFaqUnavailableError:
        return {"items": [], "source": None, "generated_at": None}

    try:
        with neo4j_client.session() as session:
            row = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
                OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {type:'faq'})
                OPTIONAL MATCH (f2:ProductGraphNode {id: $faq_id, type:'faq'})
                RETURN coalesce(f.content, f2.content, '[]') AS content,
                       coalesce(f.source, f2.source, '') AS source,
                       coalesce(f.generated_at, f2.generated_at, '') AS generated_at
                LIMIT 1
                """,
                node_id=node_id,
                shopify_id=shopify_id,
                faq_id=faq_id,
            ).single()
    except Exception:
        return {"items": [], "source": None, "generated_at": None}

    if row is None:
        return {"items": [], "source": None, "generated_at": None}
    source = str(row.get("source") or "").strip() or None
    generated_at = str(row.get("generated_at") or "").strip() or None
    return {
        "items": _parse_faq_content(row.get("content")),
        "source": source,
        "generated_at": generated_at,
    }


def set_product_faq(
    product_id: str,
    items: list[dict[str, str]],
    *,
    source: str = "claude",
) -> int:
    """Write FAQ items onto the product's FAQ node. Returns 1 if updated."""
    cleaned_items = _parse_faq_content(items)
    if not cleaned_items:
        raise ValueError("FAQ items must include at least one question/answer pair")

    node_id, shopify_id = _normalize_product_ids(product_id)
    ensure_faq_indexes()
    payload = _serialize_faq_items(cleaned_items)
    generated_at = datetime.now(timezone.utc).isoformat()

    with neo4j_client.session() as session:
        updated = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
            WITH p LIMIT 1
            MERGE (f:ProductGraphNode {id: 'faq:' + p.id})
            ON CREATE SET f.type = 'faq', f.label = 'FAQ', f.content = '[]', f.source = ''
            SET f.type = 'faq',
                f.label = 'FAQ',
                f.content = $content,
                f.source = $source,
                f.generated_at = $generated_at
            MERGE (p)-[:HAS_FAQ]->(f)
            RETURN count(f) AS count
            """,
            node_id=node_id,
            shopify_id=shopify_id,
            content=payload,
            source=source,
            generated_at=generated_at,
        ).single()["count"]
    return int(updated)


def _specs_from_graph_row(row: dict[str, Any]) -> dict[str, Any]:
    specs: dict[str, Any] = {}
    for key in _SPEC_KEYS:
        value = row.get(key)
        if value is None or value == "":
            continue
        specs[key] = value
    return specs


def _parse_numeric(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _format_tonnage_label(btu: Any) -> str | None:
    btu_val = _parse_numeric(btu)
    if btu_val is None or btu_val <= 0:
        return None
    tons = btu_val / 12_000
    # Snap to common half-ton increments for display.
    snapped = round(tons * 2) / 2
    if snapped <= 0:
        return None
    if snapped == int(snapped):
        return f"{int(snapped)}-ton"
    return f"{snapped:g}-ton"


def _format_seer2_label(seer: Any) -> str | None:
    seer_val = _parse_numeric(seer)
    if seer_val is None or seer_val <= 0:
        return None
    if seer_val == int(seer_val):
        return f"{int(seer_val)} SEER2"
    return f"{seer_val:g} SEER2"


def _format_btu_label(btu: Any) -> str | None:
    btu_val = _parse_numeric(btu)
    if btu_val is None or btu_val <= 0:
        return None
    return f"{int(round(btu_val)):,}"


def _format_afue_label(afue: Any) -> str | None:
    afue_val = _parse_numeric(afue)
    if afue_val is None or afue_val <= 0:
        return None
    if afue_val == int(afue_val):
        return f"{int(afue_val)}%"
    return f"{afue_val:g}%"


def _context_blob(context: dict[str, Any]) -> str:
    specs = context.get("specs") if isinstance(context.get("specs"), dict) else {}
    parts = [
        str(context.get("product_type") or ""),
        str(context.get("title") or ""),
        " ".join(str(t) for t in (context.get("tags") or [])),
        str(specs.get("function_category") or ""),
    ]
    return " ".join(parts).lower()


def _product_family(context: dict[str, Any]) -> str:
    """Classify product as cooling | furnace | generic for example-question selection."""
    text = _context_blob(context)
    specs = context.get("specs") if isinstance(context.get("specs"), dict) else {}

    if any(marker in text for marker in _COOLING_MARKERS):
        return "cooling"
    if any(marker in text for marker in _FURNACE_MARKERS):
        return "furnace"
    if _parse_numeric(specs.get("seer")):
        return "cooling"
    if _parse_numeric(specs.get("afue")):
        return "furnace"
    return "generic"


def _spec_str(specs: dict[str, Any], key: str) -> str | None:
    value = specs.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def list_accessory_labels(product_id: str, *, limit: int = 6) -> list[str]:
    """Distinct HAS_ACCESSORY option-set labels for a product (lightweight Neo4j read)."""
    cleaned = product_id.strip()
    if not cleaned:
        return []
    node_id, shopify_id = _normalize_product_ids(cleaned)
    try:
        _ensure_connected()
    except ProductFaqUnavailableError:
        return []

    try:
        with neo4j_client.session() as session:
            rows = session.run(
                """
                MATCH (p:ProductGraphNode {type:'product'})
                WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
                MATCH (p)-[r:HAS_ACCESSORY]->(:ProductGraphNode {type:'product'})
                WITH trim(coalesce(r.label, '')) AS label
                WHERE label <> ''
                RETURN DISTINCT label
                ORDER BY label
                LIMIT $limit
                """,
                node_id=node_id,
                shopify_id=shopify_id,
                limit=limit,
            )
            return [str(row["label"]).strip() for row in rows if row.get("label")]
    except Exception:
        return []


def get_product_example_questions(product_id: str) -> list[str]:
    """Build grounded chat example prompts for a product (separate from FAQ Q&A)."""
    cleaned = product_id.strip()
    if not cleaned:
        return []
    context = build_product_faq_context(cleaned) or {}
    faq_items = get_product_faq(cleaned)
    return build_example_questions(
        context,
        faq_items=faq_items,
        accessory_labels=list_accessory_labels(cleaned),
    )


def build_example_questions(
    context: dict[str, Any] | None,
    *,
    faq_items: list[dict[str, str]] | None = None,
    accessory_labels: list[str] | None = None,
) -> list[str]:
    """Return up to 4 chat-prompt questions grounded in product data we actually have.

    Only emits questions backed by present specs, notes, accessories, or stored FAQ
    items. Skips unanswerable marketing prompts (shipping, energy savings). Warranty
    prompts are included only when R32/graph warranty fields are present.
    """
    ctx = context or {}
    specs = ctx.get("specs") if isinstance(ctx.get("specs"), dict) else {}
    family = _product_family(ctx)
    blob = _context_blob(ctx)

    model = _spec_str(specs, "model") or str(ctx.get("sku") or "").strip() or None
    title = str(ctx.get("title") or "").strip() or None
    seer2 = _format_seer2_label(specs.get("seer"))
    tonnage = _format_tonnage_label(specs.get("btu"))
    btu_label = _format_btu_label(specs.get("btu"))
    afue = _format_afue_label(specs.get("afue"))
    refrigerant = _spec_str(specs, "refrigerant")
    voltage = _spec_str(specs, "voltage")
    stages = _spec_str(specs, "stages")
    motor_type = _spec_str(specs, "motor_type")
    airflow = _spec_str(specs, "airflow")
    warranty_parts = _spec_str(specs, "warranty_parts")
    notes = str(ctx.get("notes") or "").strip()
    labels = [str(label).strip() for label in (accessory_labels or []) if str(label).strip()]

    # Spec / relationship-backed candidates (deterministic order).
    candidates: list[str] = []

    if model:
        candidates.append(f"What are the key specs for model {model}?")
    elif title:
        candidates.append(f"What are the key specs for {title}?")

    if seer2:
        candidates.append(f"What is the SEER2 rating on this unit ({seer2})?")

    if tonnage and btu_label:
        candidates.append(
            f"What is the capacity of this {tonnage} unit ({btu_label} BTU)?"
        )
    elif btu_label:
        candidates.append(f"What is the BTU capacity of this unit ({btu_label} BTU)?")

    if afue:
        candidates.append(f"What is the AFUE rating on this furnace ({afue})?")

    if refrigerant:
        candidates.append(f"What refrigerant does this unit use ({refrigerant})?")

    if voltage:
        candidates.append(f"What voltage does this unit require ({voltage})?")

    if stages:
        candidates.append(f"How many stages does this unit have ({stages})?")

    if motor_type:
        candidates.append(f"What motor type does this unit use ({motor_type})?")

    if airflow:
        candidates.append(f"What airflow configuration does this unit support ({airflow})?")

    if warranty_parts:
        candidates.append(f"What is the registered residential parts warranty ({warranty_parts})?")

    if family == "cooling" and (
        any(m in blob for m in _HEAT_PUMP_MARKERS)
        or any(m in blob for m in _COOLING_ONLY_MARKERS)
    ):
        candidates.append("Is this a heat pump or cooling-only unit?")

    if model and family in {"cooling", "furnace"}:
        candidates.append(f"What AHRI-certified matchups work with {model}?")

    if labels:
        shown = ", ".join(labels[:3])
        candidates.append(f"What compatible accessories are available ({shown})?")

    if notes:
        candidates.append("What does the product brochure say about this unit's features?")

    # Prefer stored FAQ questions — they were generated from this product's data.
    for item in faq_items or []:
        question = str(item.get("question") or "").strip()
        if question:
            candidates.append(question)

    # Dedupe while preserving order (case-insensitive).
    selected: list[str] = []
    seen: set[str] = set()
    for question in candidates:
        key = question.casefold()
        if key in seen:
            continue
        seen.add(key)
        selected.append(question)
        if len(selected) >= EXAMPLE_QUESTIONS_TARGET:
            break

    return selected


def build_product_faq_context(product_id: str) -> dict[str, Any] | None:
    """Gather product fields for FAQ generation (SQLite detail preferred, Neo4j fallback)."""
    node_id, shopify_id = _normalize_product_ids(product_id)
    detail = get_product_detail(shopify_id)
    notes = get_product_notes(shopify_id) or ""

    if detail:
        return {
            "id": detail.get("id") or shopify_id,
            "title": detail.get("title") or "",
            "vendor": detail.get("vendor") or "",
            "product_type": detail.get("product_type") or "",
            "sku": detail.get("sku") or "",
            "handle": detail.get("handle") or "",
            "tags": detail.get("tags") or [],
            "description": detail.get("description") or "",
            "specs": detail.get("specs") or {},
            "notes": notes,
            "status": detail.get("status") or "",
        }

    try:
        _ensure_connected()
    except ProductFaqUnavailableError:
        return None

    with neo4j_client.session() as session:
        row = session.run(
            """
            MATCH (p:ProductGraphNode {type:'product'})
            WHERE p.id = $node_id OR toString(p.shopify_id) = $shopify_id
            RETURN p.id AS id,
                   toString(p.shopify_id) AS shopify_id,
                   p.title AS title,
                   p.vendor AS vendor,
                   p.product_type AS product_type,
                   p.sku AS sku,
                   p.handle AS handle,
                   p.tags AS tags,
                   p.status AS status,
                   p.btu AS btu,
                   p.afue AS afue,
                   p.seer AS seer,
                   p.stages AS stages,
                   p.motor_type AS motor_type,
                   p.airflow AS airflow,
                   p.model AS model,
                   p.voltage AS voltage,
                   p.mca AS mca,
                   p.mop AS mop,
                   p.rating AS rating,
                   p.width AS width,
                   p.height AS height,
                   p.depth AS depth,
                   p.refrigerant AS refrigerant,
                   p.warranty_parts AS warranty_parts,
                   p.warranty_parts_standard AS warranty_parts_standard,
                   p.warranty_unit AS warranty_unit,
                   p.warranty_unit_standard AS warranty_unit_standard,
                   p.warranty_parts_commercial AS warranty_parts_commercial,
                   p.warranty_parts_commercial_standard AS warranty_parts_commercial_standard,
                   p.warranty_parts_multifamily AS warranty_parts_multifamily,
                   p.warranty_parts_multifamily_standard AS warranty_parts_multifamily_standard,
                   p.warranty_unit_commercial AS warranty_unit_commercial,
                   p.warranty_unit_commercial_standard AS warranty_unit_commercial_standard,
                   p.warranty_unit_multifamily AS warranty_unit_multifamily,
                   p.warranty_unit_multifamily_standard AS warranty_unit_multifamily_standard
            LIMIT 1
            """,
            node_id=node_id,
            shopify_id=shopify_id,
        ).single()

    if row is None:
        return None

    tags_raw = row.get("tags")
    if isinstance(tags_raw, list):
        tags = [str(t) for t in tags_raw]
    elif tags_raw:
        tags = [part.strip() for part in str(tags_raw).split(",") if part.strip()]
    else:
        tags = []

    return {
        "id": str(row.get("shopify_id") or shopify_id),
        "title": row.get("title") or "",
        "vendor": row.get("vendor") or "",
        "product_type": row.get("product_type") or "",
        "sku": row.get("sku") or "",
        "handle": row.get("handle") or "",
        "tags": tags,
        "description": "",
        "specs": _specs_from_graph_row(dict(row)),
        "notes": notes,
        "status": row.get("status") or "",
    }


def _strip_json_fence(text: str) -> str:
    cleaned = text.strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", cleaned, re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return cleaned


def _repair_faq_json_text(text: str) -> str:
    """Best-effort fixes for common Claude JSON mistakes (inch marks, trailing commas)."""
    cleaned = _strip_json_fence(text)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    # Unescaped inch marks inside string values break JSON (e.g. 21", 5.09", 42").
    cleaned = re.sub(r'(\d+(?:\.\d+)?)"(?=\s+[A-Za-z]|[.;)])', r"\1 in.", cleaned)
    return cleaned


def _load_faq_json_object(text: str) -> Any:
    cleaned = _strip_json_fence(text)
    attempts = (cleaned, _repair_faq_json_text(cleaned))
    last_error: json.JSONDecodeError | None = None
    for candidate in attempts:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_error = exc
    assert last_error is not None
    raise ValueError(f"Claude FAQ response was not valid JSON: {last_error}") from last_error


def _parse_claude_faq_response(text: str) -> list[dict[str, str]]:
    parsed = _load_faq_json_object(text)
    if isinstance(parsed, dict):
        items = parsed.get("faqs") or parsed.get("items") or parsed.get("faq")
        if not isinstance(items, list):
            raise ValueError("Claude FAQ JSON missing a faqs array")
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ValueError("Claude FAQ JSON must be an object or array")

    faqs = _parse_faq_content(items)
    if len(faqs) < FAQ_COUNT_MIN:
        raise ValueError(f"Expected at least {FAQ_COUNT_MIN} FAQs, got {len(faqs)}")
    return faqs[:FAQ_COUNT_MAX]


def _clean_text(value: Any, limit: int) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _has_enough_facts(context: dict[str, Any]) -> bool:
    specs = context.get("specs") if isinstance(context.get("specs"), dict) else {}
    return bool(
        any(v not in (None, "", [], {}) for v in specs.values())
        or str(context.get("notes") or "").strip()
        or len(_clean_text(context.get("description"), 200)) >= FAQ_MIN_DESCRIPTION_CHARS
    )


def build_faq_user_prompt(context: dict[str, Any]) -> str:
    """Compact, bounded product facts (no ids/handle/status, no indented JSON, capped text)."""
    lines: list[str] = []
    for label, key in (("Title", "title"), ("Vendor", "vendor"), ("Type", "product_type"), ("SKU", "sku")):
        value = _clean_text(context.get(key), 160)
        if value:
            lines.append(f"{label}: {value}")
    tags = [_clean_text(t, 40) for t in (context.get("tags") or [])][:FAQ_TAG_LIMIT]
    if tags:
        lines.append("Tags: " + ", ".join(t for t in tags if t))
    specs = context.get("specs") if isinstance(context.get("specs"), dict) else {}
    for key, value in specs.items():
        if value in (None, "", [], {}):
            continue
        lines.append(f"{key}: {_clean_text(value, 80)}")
    description = _clean_text(context.get("description"), FAQ_DESCRIPTION_CHARS)
    if description:
        lines.append(f"Description: {description}")
    notes = _clean_text(context.get("notes"), FAQ_NOTES_CHARS)
    if notes:
        lines.append(f"Brochure notes: {notes}")
    angles = select_customer_angles(context)
    if angles:
        lines.append("Customer angles:")
        lines.extend(f"- {angle}" for angle in angles)
    return "\n".join(lines)


def build_faq_request_params(context: dict[str, Any]) -> dict[str, Any]:
    """Messages API params for one product. Raises ValueError when data is too thin."""
    if not _has_enough_facts(context):
        raise ValueError("insufficient product data for genuine FAQs (no specs, notes or description)")
    return {
        "model": settings.anthropic_model,
        "max_tokens": FAQ_GENERATION_MAX_TOKENS,
        "system": _FAQ_SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": build_faq_user_prompt(context)}],
    }


def _response_text(content: Any) -> str:
    return "".join(
        block.text
        for block in content
        if getattr(block, "type", None) == "text" and getattr(block, "text", None)
    ).strip()


def generate_faq_with_claude(context: dict[str, Any]) -> list[dict[str, str]]:
    """Call Claude to produce 5–6 FAQ items from product context."""
    api_key = settings.anthropic_api_key.strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not configured")
    params = build_faq_request_params(context)
    response = anthropic.Anthropic(api_key=api_key).messages.create(**params)
    _record_usage(getattr(response, "usage", None))
    text = _response_text(response.content)
    if not text:
        raise ValueError("Claude returned an empty FAQ response")
    return _parse_claude_faq_response(text)


def list_products_for_faq_enrichment(
    *,
    force: bool = False,
    product_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, str]]:
    """List product ids/titles that should receive FAQ enrichment."""
    ensure_faq_indexes()
    eligible = _faq_eligible_product_cypher()
    with neo4j_client.session() as session:
        if product_id:
            node_id, shopify_id = _normalize_product_ids(product_id)
            rows = session.run(
                f"""
                MATCH (p:ProductGraphNode {{type:'product'}})
                WHERE (p.id = $node_id OR toString(p.shopify_id) = $shopify_id)
                  AND {eligible}
                OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {{type:'faq'}})
                RETURN p.id AS id,
                       toString(p.shopify_id) AS shopify_id,
                       p.title AS title,
                       p.vendor AS vendor,
                       coalesce(f.content, '[]') AS content
                LIMIT 1
                """,
                node_id=node_id,
                shopify_id=shopify_id,
                excluded_vendors=_faq_excluded_vendors_param(),
            ).data()
        else:
            rows = session.run(
                f"""
                MATCH (p:ProductGraphNode {{type:'product'}})
                WHERE {eligible}
                OPTIONAL MATCH (p)-[:HAS_FAQ]->(f:ProductGraphNode {{type:'faq'}})
                RETURN p.id AS id,
                       toString(p.shopify_id) AS shopify_id,
                       p.title AS title,
                       p.vendor AS vendor,
                       coalesce(f.content, '[]') AS content
                ORDER BY p.title
                """,
                excluded_vendors=_faq_excluded_vendors_param(),
            ).data()

    selected: list[dict[str, str]] = []
    for row in rows:
        if _is_vendor_excluded_from_faq(row.get("vendor")):
            continue
        existing = _parse_faq_content(row.get("content"))
        if existing and not force:
            continue
        sid = str(row.get("shopify_id") or "").strip()
        pid = str(row.get("id") or "").strip()
        if not sid and not pid:
            continue
        selected.append(
            {
                "id": sid or pid.replace("product:", "", 1),
                "node_id": pid,
                "title": str(row.get("title") or ""),
            }
        )
        if limit is not None and len(selected) >= limit:
            break
    return selected


def _enrich_single_product_faq(
    target: dict[str, str],
    *,
    index: int,
    total: int,
    source: str,
    on_progress: Callable[[str], None] | None,
) -> tuple[bool | None, dict[str, str] | None]:
    """Generate and store FAQ for one product.

    Returns (True, None) on success, (False, failure) on error, (None, None) when skipped.
    """
    pid = target["id"]
    title = (target.get("title") or pid).replace("\n", " ").strip()
    title_short = title if len(title) <= 80 else f"{title[:77]}…"
    sku: str | None = None

    def _log(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    _log(f"[{index}/{total}] generating [{pid}] {title_short}")
    try:
        context = build_product_faq_context(pid)
        if context is None:
            _log(f"[{index}/{total}] failed [{pid}] product not found")
            return False, {"id": pid, "sku": None, "title": title, "error": "product not found"}
        if _is_vendor_excluded_from_faq(context.get("vendor")):
            _log(f"[{index}/{total}] skipped [{pid}] vendor excluded from FAQ generation")
            return None, None
        sku = str(context.get("sku") or "").strip() or None
        items = generate_faq_with_claude(context)
        with _faq_neo4j_write_semaphore:
            written = set_product_faq(pid, items, source=source)
        if written:
            _log(f"[{index}/{total}] done [{pid}] ({len(items)} faqs) {title_short}")
            return True, None
        _log(f"[{index}/{total}] failed [{pid}] product node missing")
        return False, {
            "id": pid,
            "sku": sku,
            "title": title,
            "error": "product node missing",
        }
    except Exception as exc:  # noqa: BLE001 — collect per-product failures for the script
        _log(f"[{index}/{total}] failed [{pid}] {exc}")
        return False, {"id": pid, "sku": sku, "title": title, "error": str(exc)}


def enrich_product_faqs(
    *,
    force: bool = False,
    product_id: str | None = None,
    limit: int | None = None,
    delay_seconds: float = 0.5,
    concurrency: int | None = None,
    source: str = "claude",
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Generate and store FAQs for matching products. Idempotent unless force=True."""

    def _log(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    workers = max(1, concurrency if concurrency is not None else settings.faq_enrich_concurrency)

    _log("Listing products that need FAQ enrichment…")
    targets = list_products_for_faq_enrichment(
        force=force, product_id=product_id, limit=limit
    )
    total = len(targets)
    _log(f"Queued {total:,} product(s) for FAQ enrichment")
    _log(
        f"Starting Claude generation "
        f"({workers} parallel worker{'s' if workers != 1 else ''})"
    )

    enriched = 0
    skipped = 0
    failed: list[dict[str, str]] = []

    if workers <= 1:
        for index, target in enumerate(targets, start=1):
            success, failure = _enrich_single_product_faq(
                target,
                index=index,
                total=total,
                source=source,
                on_progress=on_progress,
            )
            if success:
                enriched += 1
            elif failure:
                failed.append(failure)
            if delay_seconds > 0 and index < total:
                time.sleep(delay_seconds)
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(
                    _enrich_single_product_faq,
                    target,
                    index=index,
                    total=total,
                    source=source,
                    on_progress=on_progress,
                ): target
                for index, target in enumerate(targets, start=1)
            }
            for future in as_completed(futures):
                success, failure = future.result()
                if success:
                    enriched += 1
                elif failure:
                    failed.append(failure)

    _log(
        f"Finished: enriched={enriched} failed={len(failed)}"
    )

    return {
        "targeted": total,
        "enriched": enriched,
        "skipped": skipped,
        "failed": failed,
    }


def enrich_product_faqs_batch(
    *,
    force: bool = False,
    product_id: str | None = None,
    limit: int | None = None,
    source: str = "claude-batch",
    poll_seconds: float = 30.0,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Bulk FAQ generation via the Message Batches API (50% cheaper, no rate-limit juggling).

    Submits all chunks first so Anthropic processes them concurrently, then polls and writes
    results. Products with too little data are reported as failed without spending tokens.
    """

    def _log(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    api_key = settings.anthropic_api_key.strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not configured")
    client = anthropic.Anthropic(api_key=api_key)

    targets = list_products_for_faq_enrichment(force=force, product_id=product_id, limit=limit)
    total = len(targets)
    _log(f"Queued {total:,} product(s) for batch FAQ generation")

    failed: list[dict[str, str]] = []
    enriched = 0
    submitted: list[tuple[str, dict[str, dict[str, str]]]] = []  # (batch_id, custom_id -> target)

    def _flush(requests: list[dict[str, Any]], mapping: dict[str, dict[str, str]]) -> None:
        if not requests:
            return
        batch = client.messages.batches.create(requests=requests)
        submitted.append((batch.id, mapping))
        _log(f"Submitted batch {batch.id} ({len(requests):,} requests)")

    requests: list[dict[str, Any]] = []
    mapping: dict[str, dict[str, str]] = {}
    for index, target in enumerate(targets):
        title = (target.get("title") or target["id"]).replace("\n", " ").strip()
        try:
            context = build_product_faq_context(target["id"])
            if context is None:
                raise ValueError("product not found")
            if _is_vendor_excluded_from_faq(context.get("vendor")):
                continue
            params = build_faq_request_params(context)
        except Exception as exc:  # noqa: BLE001
            failed.append({"id": target["id"], "sku": None, "title": title, "error": str(exc)})
            continue
        custom_id = f"p{index}"
        requests.append({"custom_id": custom_id, "params": params})
        mapping[custom_id] = {**target, "title": title, "sku": str(context.get("sku") or "")}
        if len(requests) >= FAQ_BATCH_CHUNK:
            _flush(requests, mapping)
            requests, mapping = [], {}
    _flush(requests, mapping)

    for batch_id, batch_map in submitted:
        while True:
            status = client.messages.batches.retrieve(batch_id)
            if status.processing_status == "ended":
                break
            counts = status.request_counts
            _log(f"Batch {batch_id}: {counts.succeeded:,} done, {counts.processing:,} processing")
            time.sleep(poll_seconds)
        for entry in client.messages.batches.results(batch_id):
            target = batch_map.get(entry.custom_id)
            if target is None:
                continue
            fail = {"id": target["id"], "sku": target.get("sku") or None, "title": target["title"]}
            if entry.result.type != "succeeded":
                failed.append({**fail, "error": f"batch result: {entry.result.type}"})
                continue
            try:
                _record_usage(getattr(entry.result.message, "usage", None))
                items = _parse_claude_faq_response(_response_text(entry.result.message.content))
                with _faq_neo4j_write_semaphore:
                    written = set_product_faq(target["id"], items, source=source)
                if written:
                    enriched += 1
                else:
                    failed.append({**fail, "error": "product node missing"})
            except Exception as exc:  # noqa: BLE001
                failed.append({**fail, "error": str(exc)})
        _log(f"Batch {batch_id} ingested: enriched={enriched} failed={len(failed)}")

    return {"targeted": total, "enriched": enriched, "skipped": 0, "failed": failed}
