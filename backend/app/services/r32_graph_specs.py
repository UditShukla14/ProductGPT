"""Allowlisted R-32 engineering columns → typed ProductGraphNode properties.

Only essential HVAC fields are promoted. Shipping, commerce, and empty PIM
columns stay in SQLite `engineering_products.raw_json` and are not written to Neo4j.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Excel column → (graph_key, parser_name)
_R32_COLUMN_MAP: dict[str, tuple[str, str]] = {
    "SKU": ("sku", "str"),
    "brand": ("brand", "str"),
    "productFamily": ("product_family", "str"),
    "seriesName": ("series", "str"),
    "releaseStatus": ("engineering_status", "str"),
    "productCategory": ("product_category", "str"),
    "productClassPim": ("product_class", "str"),
    "functionCategory": ("function_category", "str"),
    "unitType": ("unit_type", "str"),
    "systemFamily": ("system_family", "str"),
    "marketType": ("market_type", "str"),
    "tonnage": ("tonnage", "float"),
    "afue": ("afue", "percent"),
    "seer2Hsvtc": ("seer", "float"),
    "modelEfficiency": ("model_efficiency", "str"),
    "eer2Hsvtc": ("eer", "float"),
    "hspf2Hsvtc": ("hspf", "float"),
    "coolingCapacityRated": ("cooling_capacity_btu", "btu"),
    "heatingCapacityRated": ("heating_capacity_btu", "btu"),
    "highfireInputCapacity": ("furnace_input_btu", "btu"),
    "highfireOutputCapacity": ("furnace_output_btu", "btu"),
    "refrigerantType": ("refrigerant", "refrigerant"),
    "powerVoltage": ("voltage", "voltage"),
    "powerPhase": ("phase", "str"),
    "powerFrequency": ("frequency", "str"),
    "minCircuitAmps": ("min_circuit_amps", "str"),
    "maxOvercurrentProtection": ("max_overcurrent_protection", "str"),
    "compressorStages": ("stages", "str"),
    "compressorType": ("compressor_type", "str"),
    "motorSpeedType": ("motor_type", "str"),
    "dimensionsUnitWidth": ("width", "str"),
    "dimensionsUnitHeight": ("height", "str"),
    "dimensionsUnitDepth": ("depth", "str"),
    "installationType": ("installation_type", "str"),
    "installationConfiguration": ("airflow", "str"),
    "communicationFeatureType": ("communication", "str"),
    "shortDescription": ("short_description", "str"),
    "soundPressureHighCooling": ("sound_db", "str"),
    "weightUnit": ("weight", "str"),
    "factoryStdRefrigerantCharge": ("refrigerant_charge", "str"),
    "standardLineSetLengthMax": ("lineset_max", "str"),
    "standardLineSetLengthVertical": ("lineset_vertical", "str"),
    "valveSizeLiquidOd": ("liquid_line", "str"),
    "valveSizeSuctionOd": ("suction_line", "str"),
    "expansionDevice": ("expansion_device", "str"),
    "heatExchangerType": ("heat_exchanger", "str"),
    "noxBurnerType": ("nox_burner", "str"),
    "numberOfBurners": ("number_of_burners", "int"),
    "numberOfSpeeds": ("number_of_speeds", "int"),
    "casedVsUncased": ("cased", "str"),
    # Warranties — customers ask about these often. Labor columns are empty in this file.
    "registeredPartsWarrantyResidential": ("warranty_parts", "str"),
    "standardPartsWarrantyResidential": ("warranty_parts_standard", "str"),
    "registeredUnitReplacementWarrantyResidential": ("warranty_unit", "str"),
    "standardUnitReplacementWarrantyResidential": ("warranty_unit_standard", "str"),
    "registeredPartsWarrantyCommercial": ("warranty_parts_commercial", "str"),
    "standardPartsWarrantyCommercial": ("warranty_parts_commercial_standard", "str"),
    "registeredPartsWarrantyMultifamily": ("warranty_parts_multifamily", "str"),
    "standardPartsWarrantyMultifamily": ("warranty_parts_multifamily_standard", "str"),
    "registeredUnitReplacementWarrantyCommercial": ("warranty_unit_commercial", "str"),
    "standardUnitReplacementWarrantyCommercial": ("warranty_unit_commercial_standard", "str"),
    "registeredUnitReplacementWarrantyMultifamily": ("warranty_unit_multifamily", "str"),
    "standardUnitReplacementWarrantyMultifamily": ("warranty_unit_multifamily_standard", "str"),
    "universalProductCodeUpc": ("upc", "str"),
}

# Warranty props written to the graph / chat specs (all non-empty R32 warranty columns).
WARRANTY_SPEC_KEYS: tuple[str, ...] = (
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

# Keys that already exist on Shopify ProductGraphNode product nodes.
# R32 fills gaps only (Shopify metafield values win when present).
GAP_FILL_KEYS: frozenset[str] = frozenset(
    {
        "btu",
        "afue",
        "seer",
        "eer",
        "hspf",
        "function_category",
        "refrigerant",
        "voltage",
        "phase",
        "frequency",
        "min_circuit_amps",
        "max_overcurrent_protection",
        "stages",
        "motor_type",
        "airflow",
        "width",
        "height",
        "depth",
        "model",
    }
)

_REFRIGERANT_FUNCTION_MARKERS = (
    "cooling",
    "heat pump",
    "air handler",
    "coil",
)

_BTU_NUM_RE = re.compile(r"(\d[\d,]*)")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)")
_VOLTAGE_RE = re.compile(r"(\d{2,3})")
_REFRIGERANT_RE = re.compile(r"\b(r[\s\-]?32|r[\s\-]?410a)\b", re.I)
_SEER_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*seer(?:2)?\b", re.I)


def _cell(row: dict[str, Any], column: str) -> str | None:
    value = row.get(column)
    if value is None:
        return None
    if isinstance(value, float) and value != value:  # NaN
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    return text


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


def _parse_float(raw: str) -> float | None:
    match = _PERCENT_RE.search(raw.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _parse_int(raw: str) -> int | None:
    match = _PERCENT_RE.search(raw.replace(",", ""))
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    if number.is_integer():
        return int(number)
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
    match = _REFRIGERANT_RE.search(raw)
    if not match:
        return None
    return re.sub(r"[\s\-]+", "", match.group(1)).lower()


_PARSERS = {
    "btu": _parse_btu,
    "percent": _parse_percent,
    "float": _parse_float,
    "int": _parse_int,
    "voltage": _parse_voltage,
    "refrigerant": _parse_refrigerant,
    "str": lambda raw: raw.strip() or None,
}


def _allows_refrigerant(function_category: str | None) -> bool:
    blob = (function_category or "").lower()
    return any(marker in blob for marker in _REFRIGERANT_FUNCTION_MARKERS)


def _row_from_raw_json(raw_json: str | None) -> dict[str, Any]:
    if not raw_json:
        return {}
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def extract_r32_specs(row: dict[str, Any]) -> dict[str, Any]:
    """Return typed graph props from one R-32 engineering Excel/JSON row."""
    specs: dict[str, Any] = {}

    for column, (graph_key, parser_name) in _R32_COLUMN_MAP.items():
        raw = _cell(row, column)
        if raw is None:
            continue
        parsed = _PARSERS[parser_name](raw)
        if parsed is not None:
            specs[graph_key] = parsed

    sku = specs.get("sku")
    if isinstance(sku, str) and sku:
        specs["model"] = sku

    # Derive BTU from tonnage when capacity fields are sparse.
    if "btu" not in specs and isinstance(specs.get("tonnage"), (int, float)):
        specs["btu"] = int(round(float(specs["tonnage"]) * 12_000))
    if "btu" not in specs and isinstance(specs.get("cooling_capacity_btu"), int):
        specs["btu"] = specs["cooling_capacity_btu"]
    if "btu" not in specs and isinstance(specs.get("furnace_input_btu"), int):
        specs["btu"] = specs["furnace_input_btu"]

    # modelEfficiency often carries "15.2 SEER2" when seer2Hsvtc is empty.
    if "seer" not in specs:
        efficiency = specs.get("model_efficiency")
        if isinstance(efficiency, str):
            match = _SEER_RE.search(efficiency)
            if match:
                try:
                    specs["seer"] = float(match.group(1))
                except ValueError:
                    pass

    function_category = specs.get("function_category")
    if isinstance(function_category, str):
        function_category = function_category.strip() or None
        if function_category:
            specs["function_category"] = function_category

    if "refrigerant" in specs and not _allows_refrigerant(
        function_category if isinstance(function_category, str) else None
    ):
        specs.pop("refrigerant", None)

    specs["source_r32"] = True
    return {key: value for key, value in specs.items() if value is not None}


def extract_r32_specs_from_product(*, sku: str, raw_json: str | None) -> dict[str, Any]:
    row = _row_from_raw_json(raw_json)
    if "SKU" not in row and sku:
        row = {**row, "SKU": sku}
    return extract_r32_specs(row)


def warranty_specs_from_r32(specs: dict[str, Any]) -> dict[str, Any]:
    """Subset of R32 specs that are warranty fields only."""
    return {
        key: specs[key]
        for key in WARRANTY_SPEC_KEYS
        if key in specs and specs[key] is not None and specs[key] != ""
    }


def split_gap_fill_and_always(specs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Partition specs for Cypher coalesce (gap-fill) vs unconditional SET."""
    gap: dict[str, Any] = {}
    always: dict[str, Any] = {}
    for key, value in specs.items():
        if key == "source_r32":
            always[key] = value
            continue
        if key in GAP_FILL_KEYS:
            gap[key] = value
        else:
            always[key] = value
    return gap, always
