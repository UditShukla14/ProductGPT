"""Map Shopify product metafields → typed HVAC specs for graph + recommendations + chat.

Only allowlisted namespace/key pairs are promoted. Marketing HTML, ad feeds, and
opaque metaobject GIDs are intentionally ignored.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.text_canon import canonical_key, fold_tokens, normalize_text

# Coarse families that legitimately carry refrigerant. Gas furnaces alone do not.
_REFRIGERANT_EQUIPMENT_MARKERS = (
    "air conditioner",
    "heat pump",
    "coil",
    "condenser",
    "evaporator",
    "mini split",
    "mini-split",
    "ductless",
    "package",
    "ptac",
    "vtac",
    "central ducted",
    "split system",
    "outdoor unit",
)

# (namespace.lower(), key.lower()) → (spec_key, parser_name)
_METAFIELD_SPEC_MAP: dict[tuple[str, str], tuple[str, str]] = {
    ("custom", "total_outdoor_unit_s_btu"): ("btu", "btu"),
    ("goodman", "btu_furnace"): ("btu", "btu"),
    ("custom", "furnace_efficiency_afue_"): ("afue", "percent"),
    ("custom", "function_category"): ("function_category", "str"),
    ("custom", "ahri_no"): ("model", "str"),
    ("custom", "refrigerant_type"): ("refrigerant", "refrigerant"),
    ("custom", "voltage_requirements"): ("voltage", "voltage"),
    ("custom", "power_phase_single_three_"): ("phase", "str"),
    ("custom", "power_frequency"): ("frequency", "str"),
    ("custom", "motor_speed_type"): ("motor_type", "str"),
    ("custom", "min_circuit_amps"): ("min_circuit_amps", "str"),
    ("custom", "max_overcurrent_protection"): ("max_overcurrent_protection", "str"),
    ("custom", "dimensions_unit_width_"): ("width", "str"),
    ("custom", "dimensions_unit_height_"): ("height", "str"),
    ("custom", "dimensions_unit_depth_"): ("depth", "str"),
    ("goodman", "airflow_direction"): ("airflow", "str"),
    ("goodman", "burner_stages"): ("stages", "str"),
    ("goodman", "cabinet_width"): ("cabinet_width", "str"),
    ("global", "description_tag"): ("seo_description", "str"),
    ("reviews", "rating"): ("rating", "rating"),
    ("reviews", "rating_count"): ("rating_count", "int"),
}

# Keys written onto ProductGraphNode / ShopifyNode product properties.
GRAPH_SPEC_KEYS: tuple[str, ...] = (
    "btu",
    "afue",
    "seer",
    "function_category",
    "model",
    "refrigerant",
    "voltage",
    "phase",
    "frequency",
    "motor_type",
    "stages",
    "airflow",
    "cabinet_width",
    "min_circuit_amps",
    "max_overcurrent_protection",
    "width",
    "height",
    "depth",
    "seo_description",
    "rating",
    "rating_count",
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
    "nox_burner",
    "number_of_burners",
    "number_of_speeds",
)

# Compact subset for LLM product context (no marketing text).
CHAT_SPEC_KEYS: tuple[str, ...] = (
    "model",
    "function_category",
    "btu",
    "afue",
    "seer",
    "stages",
    "motor_type",
    "airflow",
    "refrigerant",
    "voltage",
    "phase",
    "frequency",
    "min_circuit_amps",
    "max_overcurrent_protection",
    "width",
    "height",
    "depth",
    "cabinet_width",
    "rating",
    "rating_count",
    "nox_burner",
    "number_of_burners",
    "number_of_speeds",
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

_BTU_NUM_RE = re.compile(r"(\d[\d,]*)")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)")
_VOLTAGE_RE = re.compile(r"(\d{2,3})")
_REFRIGERANT_RE = re.compile(r"\b(r[\s\-]?32|r[\s\-]?410a)\b", re.I)
_SEER_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*seer(?:2)?\b", re.I)


def _first_str(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _metafield_index(metafields: Any) -> dict[tuple[str, str], str]:
    if not isinstance(metafields, list):
        return {}
    indexed: dict[tuple[str, str], str] = {}
    for item in metafields:
        if not isinstance(item, dict):
            continue
        namespace = _first_str(item, "namespace")
        key = _first_str(item, "key")
        value = item.get("value")
        if not namespace or not key or value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        indexed[(namespace.lower(), key.lower())] = text
    return indexed


def _parse_btu(raw: str) -> int | None:
    match = _BTU_NUM_RE.search(raw)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _parse_percent(raw: str) -> int | None:
    match = _PERCENT_RE.search(raw)
    if not match:
        return None
    try:
        return int(float(match.group(1)))
    except ValueError:
        return None


def _parse_int(raw: str) -> int | None:
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def _parse_voltage(raw: str) -> int | None:
    match = _VOLTAGE_RE.search(raw)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _parse_refrigerant(raw: str) -> str | None:
    tokens = fold_tokens(raw)
    for code in ("r32", "r410a", "r454b"):
        if code in tokens:
            return code
    match = _REFRIGERANT_RE.search(raw)
    if not match:
        return None
    key = canonical_key(match.group(0))
    return key or re.sub(r"[\s\-]+", "", match.group(1)).lower()


def _parse_rating(raw: str) -> float | None:
    text = raw.strip()
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return _parse_float(text)
    if isinstance(payload, dict):
        value = payload.get("value")
        return _parse_float(value)
    return _parse_float(payload)


def _parse_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_PARSERS = {
    "btu": _parse_btu,
    "percent": _parse_percent,
    "int": _parse_int,
    "voltage": _parse_voltage,
    "refrigerant": _parse_refrigerant,
    "rating": _parse_rating,
    "str": lambda raw: (raw.strip() or None),
}


def _category_blob(product: dict[str, Any], *, function_category: str | None = None) -> str:
    parts = [
        _first_str(product, "product_type", "type") or "",
        function_category or "",
        _first_str(product, "title") or "",
    ]
    return normalize_text(" ".join(parts))


def _allows_refrigerant(product: dict[str, Any], *, function_category: str | None = None) -> bool:
    blob = _category_blob(product, function_category=function_category)
    folded = fold_tokens(blob)
    if folded & {"heatpump", "minisplit", "coil", "condenser", "package", "ptac", "vtac"}:
        return True
    return any(normalize_text(marker) in blob for marker in _REFRIGERANT_EQUIPMENT_MARKERS)


def _coerce_existing(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key in {"btu", "afue", "voltage", "rating_count"}:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if key == "btu":
            return _parse_btu(str(value))
        if key == "afue":
            return _parse_percent(str(value))
        if key == "voltage":
            return _parse_voltage(str(value))
        return _parse_int(str(value))
    if key in {"rating", "seer"}:
        if isinstance(value, (int, float)):
            return float(value)
        return _parse_float(value)
    if key == "refrigerant":
        return _parse_refrigerant(str(value))
    text = str(value).strip()
    return text or None


def _seer_from_text(product: dict[str, Any]) -> float | None:
    for key in ("title", "description"):
        text = _first_str(product, key) or ""
        match = _SEER_RE.search(text)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                continue
    return None


def _model_from_variants(product: dict[str, Any]) -> str | None:
    variants = product.get("variants")
    if not isinstance(variants, list):
        return None
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        sku = _first_str(variant, "sku")
        if sku:
            return sku.strip()
    return None


def extract_product_specs(product: dict[str, Any]) -> dict[str, Any]:
    """Return typed HVAC specs from node props and/or Shopify metafields.

    Prefers explicit node properties (already ingested), then allowlisted metafields.
    Refrigerant is dropped unless the product looks like cooling equipment.
    """
    specs: dict[str, Any] = {}

    for key in GRAPH_SPEC_KEYS:
        if key not in product:
            continue
        coerced = _coerce_existing(key, product.get(key))
        if coerced is not None:
            specs[key] = coerced

    indexed = _metafield_index(product.get("metafields"))
    # Prefer custom BTU over brand furnace BTU when both exist.
    ordered_keys = sorted(
        indexed.keys(),
        key=lambda pair: 0 if pair[0] == "custom" else 1,
    )
    for namespace_key in ordered_keys:
        mapping = _METAFIELD_SPEC_MAP.get(namespace_key)
        if mapping is None:
            continue
        spec_key, parser_name = mapping
        if spec_key in specs and spec_key == "btu" and namespace_key[0] != "custom":
            continue
        if spec_key in specs and spec_key != "btu":
            continue
        parser = _PARSERS[parser_name]
        parsed = parser(indexed[namespace_key])
        if parsed is not None:
            specs[spec_key] = parsed

    function_category = specs.get("function_category")
    if isinstance(function_category, str):
        function_category = function_category.strip() or None
        if function_category:
            specs["function_category"] = function_category

    if "refrigerant" in specs and not _allows_refrigerant(
        product, function_category=function_category if isinstance(function_category, str) else None
    ):
        specs.pop("refrigerant", None)

    if "seer" not in specs:
        seer = _seer_from_text(product)
        if seer is not None:
            specs["seer"] = seer

    if "model" not in specs:
        model = _model_from_variants(product)
        if model:
            specs["model"] = model

    return {key: specs[key] for key in GRAPH_SPEC_KEYS if key in specs and specs[key] is not None}


def compact_specs_for_chat(specs: dict[str, Any]) -> dict[str, Any]:
    """Subset of specs safe/useful for LLM product context."""
    return {key: specs[key] for key in CHAT_SPEC_KEYS if key in specs and specs[key] is not None}
