"""Shopify product catalog search and option-set accessory recommendations from synced SQLite DBs."""

from __future__ import annotations

import re
from typing import Any

_BTU_RE = re.compile(r"(\d[\d,]*)\s*btu\b", re.I)
_ZONE_COUNT_RE = re.compile(r"\b(\d+)\s*[- ]?zones?\b", re.I)
_SINGLE_ZONE_RE = re.compile(r"\bsingle\s+zone\b", re.I)
_MULTI_ZONE_RE = re.compile(r"\bmulti[\s\-]?zone\b", re.I)
_MODEL_TOKEN_RE = re.compile(r"^[A-Z0-9][A-Z0-9._/-]{2,}$", re.I)
_SEER_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*seer(?:2)?\b", re.I)
_VOLTAGE_RE = re.compile(r"\b(115|208|220|230|240|265)\s*v(?:olt)?s?\b", re.I)
_REFRIGERANT_RE = re.compile(r"\b(r[\s\-]?32|r[\s\-]?410a)\b", re.I)
# Near-capacity tolerance for nominal vs rated BTU (e.g. 12,000 title vs 11,500 rated).
_BTU_TOLERANCE = 1000
# Minimum similarity score before a product is treated as "related".
_MIN_RELATED_SCORE = 55
_COMPONENT_TYPE_MARKERS = (
    "condenser",
    "outdoor unit",
    "indoor",
    "wall unit",
    "accessory",
    "accessories",
    "parts",
    "lineset",
    "thermostat",
)
_KIND_LABELS = {
    "mini_split_system": "Mini-split system",
    "multi_position_system": "Multi-position system",
    "ptac": "PTAC",
    "vtac": "VTAC",
    "package_system": "Package system",
    "component": "Component",
    "other": "Other",
}
# Kinds compared at the same capacity across brands (other tonnages are not "related").
_SAME_CAPACITY_ONLY_KINDS = frozenset(
    {"mini_split_system", "ptac", "vtac", "component", "other"}
)

from app.shopify.graph.builder import _primary_image_url, _variants
from app.shopify.option_sets import accessories_for_product
from app.shopify.product_specs import compact_specs_for_chat, extract_product_specs
from app.shopify.storage import load_all_records, load_record_by_id
from app.text_canon import (
    canonical_key,
    fold_tokens,
    normalize_text,
    token_similarity,
    values_equal,
    values_similar,
)


def _first_str(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if item is not None and str(item).strip()]


def _primary_variant(product: dict[str, Any]) -> dict[str, Any] | None:
    variants = _variants(product)
    return variants[0] if variants else None


def product_to_summary(product: dict[str, Any]) -> dict[str, Any]:
    product_id = _first_str(product, "id", "shopify_id") or ""
    variant = _primary_variant(product)
    return {
        "id": product_id,
        "title": _first_str(product, "title", "name") or product_id,
        "vendor": _first_str(product, "vendor"),
        "product_type": _first_str(product, "product_type", "type"),
        "sku": _first_str(variant, "sku") if variant else None,
        "price": _first_str(variant, "price") if variant else None,
        "image_url": _primary_image_url(product),
        "status": _first_str(product, "status"),
        "handle": _first_str(product, "handle"),
    }


def product_to_detail(product: dict[str, Any]) -> dict[str, Any]:
    summary = product_to_summary(product)
    variants = _variants(product)
    specs = compact_specs_for_chat(extract_product_specs(product))
    return {
        **summary,
        "shopify_gid": _first_str(product, "shopify_id"),
        "description": _first_str(product, "description", "body_html"),
        "tags": _string_list(product.get("tags")),
        "specs": specs,
        "inventory_quantity": variant.get("inventory_quantity") if (variant := _primary_variant(product)) else None,
        "available_for_sale": variant.get("available_for_sale") if variant else None,
        "variants": [
            {
                "id": _first_str(item, "id"),
                "sku": _first_str(item, "sku"),
                "title": _first_str(item, "title"),
                "price": _first_str(item, "price"),
                "inventory_quantity": item.get("inventory_quantity"),
                "available_for_sale": item.get("available_for_sale"),
            }
            for item in variants
        ],
        "created_at": _first_str(product, "created_at"),
        "updated_at": _first_str(product, "updated_at"),
    }


def _search_score(product: dict[str, Any], query: str) -> int:
    q = query.lower().strip()
    title = (_first_str(product, "title") or "").lower()
    handle = (_first_str(product, "handle") or "").lower()
    vendor = (_first_str(product, "vendor") or "").lower()
    product_type = (_first_str(product, "product_type", "type") or "").lower()
    tags = [tag.lower() for tag in _string_list(product.get("tags"))]
    blob = " ".join([title, handle, vendor, product_type, *tags])

    score = 0
    for variant in _variants(product):
        sku = (_first_str(variant, "sku") or "").lower()
        if sku == q:
            score = max(score, 120)
        elif sku.startswith(q):
            score = max(score, 100)
        elif q in sku:
            score = max(score, 80)

    product_id = _first_str(product, "id")
    shopify_gid = _first_str(product, "shopify_id") or ""
    if product_id == query or shopify_gid.endswith(f"/{query}"):
        score = max(score, 110)

    if title.startswith(q):
        score = max(score, 90)
    elif q in title:
        score = max(score, 70)

    if handle.startswith(q):
        score = max(score, 60)
    elif q in handle:
        score = max(score, 50)

    if any(tag == q for tag in tags):
        score = max(score, 55)
    elif any(q in tag for tag in tags):
        score = max(score, 45)

    if q in vendor:
        score = max(score, 40)
    if q in product_type:
        score = max(score, 35)
    if q in handle:
        score = max(score, 30)

    # Multi-word queries like "wrangler single stage gas furnace":
    # require token hits across vendor/title/type (whole-string match fails otherwise).
    tokens = [token for token in q.split() if len(token) >= 2]
    if len(tokens) >= 2:
        hits = sum(1 for token in tokens if token in blob)
        if hits == len(tokens):
            score = max(score, 85)
        elif hits >= max(2, len(tokens) - 1):
            score = max(score, 60)
        elif hits > 0 and any(token in vendor for token in tokens):
            score = max(score, 45)

    return score


def search_products(query: str, *, limit: int = 10) -> list[dict[str, Any]]:
    normalized = query.strip()
    if len(normalized) < 2:
        return []

    scored: list[tuple[int, dict[str, Any]]] = []
    for product in _cached_products_for_search():
        score = _search_score(product, normalized)
        if score > 0:
            scored.append((score, product))

    scored.sort(key=lambda item: (-item[0], item[1].get("title", "")))
    return [product_to_summary(product) for _, product in scored[:limit]]


_products_search_cache: list[dict[str, Any]] | None = None


def clear_product_search_cache() -> None:
    """Drop the in-memory product list used by SQLite search fallback."""
    global _products_search_cache
    _products_search_cache = None


def _cached_products_for_search() -> list[dict[str, Any]]:
    global _products_search_cache
    if _products_search_cache is None:
        _products_search_cache = load_all_records("products")
    return _products_search_cache


def get_product_detail(product_id: str) -> dict[str, Any] | None:
    product = load_record_by_id("products", product_id.strip())
    if product is None:
        return None
    return product_to_detail(product)


def _product_search_text(product: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "product_type", "type", "description", "handle"):
        value = _first_str(product, key)
        if value:
            parts.append(value)
    parts.extend(_string_list(product.get("tags")))
    for variant in _variants(product):
        for key in ("sku", "title"):
            value = _first_str(variant, key)
            if value:
                parts.append(value)
    return " ".join(parts).lower()


def _extract_btu_digits(product: dict[str, Any], *, blob: str | None = None) -> str | None:
    texts = (
        " ".join(_string_list(product.get("tags"))),
        _first_str(product, "title") or "",
        _first_str(product, "description") or "",
    )
    if blob is not None:
        texts = (blob, *texts)
    for text in texts:
        match = _BTU_RE.search(text)
        if match:
            return match.group(1).replace(",", "")
    return None


def _extract_zone_count(product: dict[str, Any], *, blob: str | None = None) -> int | None:
    blob = _product_search_text(product) if blob is None else blob
    if _SINGLE_ZONE_RE.search(blob):
        return 1
    if _MULTI_ZONE_RE.search(blob):
        match = _ZONE_COUNT_RE.search(blob)
        return int(match.group(1)) if match else 2
    match = _ZONE_COUNT_RE.search(blob)
    if match:
        return int(match.group(1))
    product_type = (_first_str(product, "product_type", "type") or "").lower()
    if "single zone" in product_type or "single-zone" in product_type:
        return 1
    if "multi-zone" in product_type or "multi zone" in product_type:
        return 2
    return None


def _extract_zone_match_terms(product: dict[str, Any]) -> list[str]:
    terms: list[str] = []
    zone_count = _extract_zone_count(product)
    if zone_count == 1:
        terms.extend(["single zone", "1 zone", "1-zone"])
    elif zone_count and zone_count > 1:
        terms.extend(
            [
                f"{zone_count} zone",
                f"{zone_count}-zone",
                f"{zone_count} zone rooms",
                "multi zone",
                "multi-zone",
            ]
        )
    return list(dict.fromkeys(terms))


def _text_contains_btu(text: str, btu_digits: str) -> bool:
    normalized = text.replace(",", "").replace(" ", "")
    if btu_digits in normalized:
        return True
    try:
        formatted = f"{int(btu_digits):,}"
    except ValueError:
        return False
    return formatted.lower() in text


def _text_contains_zone_term(text: str, zone_terms: list[str]) -> bool:
    return any(term in text for term in zone_terms)


def _format_zone_display(product: dict[str, Any]) -> str | None:
    zone_count = _extract_zone_count(product)
    if zone_count == 1:
        return "Single zone"
    if zone_count and zone_count > 1:
        return f"{zone_count} zone"
    return None


def _format_btu_display(btu_digits: str) -> str:
    try:
        return f"{int(btu_digits):,} BTU"
    except ValueError:
        return f"{btu_digits} BTU"


def _normalize_type_tokens(product_type: str) -> str:
    """Backward-compatible alias for normalize_text."""
    return normalize_text(product_type)


def fold_product_type_tokens(product_type: str) -> frozenset[str]:
    """Backward-compatible alias — prefer app.text_canon.fold_tokens."""
    return fold_tokens(product_type)


def canonical_product_type(product_type: str) -> str:
    """Backward-compatible alias — prefer app.text_canon.canonical_key."""
    return canonical_key(product_type)


def product_type_similarity(source_type: str, candidate_type: str) -> float:
    """Backward-compatible alias — prefer app.text_canon.token_similarity."""
    return token_similarity(source_type, candidate_type)


def _detect_product_kind(product: dict[str, Any], *, blob: str | None = None) -> str:
    """Coarse product family used as a hard gate for related matching."""
    product_type = _first_str(product, "product_type", "type") or ""
    type_blob = normalize_text(product_type)
    folded = fold_tokens(product_type)
    if blob is None:
        blob = _product_search_text(product)

    if any(marker in type_blob for marker in _COMPONENT_TYPE_MARKERS):
        return "component"
    if "indoorunit" in folded or "indoor" in folded:
        return "component"
    if any(marker in blob for marker in ("condenser only", "outdoor unit only", "indoor unit only")):
        return "component"
    if "ptac" in folded or "ptac" in type_blob or re.search(r"\bptac\b", blob):
        return "ptac"
    if "vtac" in folded or "vtac" in type_blob or re.search(r"\bvtac\b", blob) or "vertical zoneline" in blob:
        return "vtac"
    if "package" in folded or "package" in type_blob or "packaged" in blob:
        return "package_system"

    if "multiposition" in folded and (
        folded & {"heatpump", "airhandler", "hyperheat"}
        or "heat pump" in blob
        or "hyper heat" in blob
        or "air handler" in blob
    ):
        return "multi_position_system"

    if (
        "minisplit" in folded
        or "ductless" in type_blob
        or "mini split" in blob
        or "mini-split" in blob
        or "ductless" in blob
    ):
        return "mini_split_system"
    if (
        type_blob == "split heat pump"
        or type_blob.startswith("split heat pump ")
        or "split heat pump" in blob
    ):
        return "mini_split_system"

    if type_blob:
        return f"type:{type_blob}"
    return "other"


def _extract_product_profile(product: dict[str, Any]) -> dict[str, Any]:
    text = _product_search_text(product)
    title = (_first_str(product, "title") or "").lower()
    specs = extract_product_specs(product)
    btu_digits = _extract_btu_digits(product, blob=text)
    seer_match = _SEER_RE.search(title) or _SEER_RE.search(text)
    voltage_match = _VOLTAGE_RE.search(title) or _VOLTAGE_RE.search(text)
    refrigerant_match = _REFRIGERANT_RE.search(text)

    heat_pump: bool | None = None
    if "heat pump" in text:
        heat_pump = True
    elif "cooling only" in text or "cool only" in text:
        heat_pump = False

    btu = specs.get("btu")
    if btu is None and btu_digits:
        btu = int(btu_digits)

    seer = specs.get("seer")
    if seer is None and seer_match:
        seer = float(seer_match.group(1))

    voltage = specs.get("voltage")
    if voltage is None and voltage_match:
        voltage = int(voltage_match.group(1))

    refrigerant = specs.get("refrigerant")
    if not refrigerant and refrigerant_match:
        refrigerant = canonical_key(refrigerant_match.group(0)) or re.sub(
            r"[\s\-]+", "", refrigerant_match.group(1)
        ).lower()

    return {
        "kind": _detect_product_kind(product, blob=text),
        "btu": btu,
        "afue": specs.get("afue"),
        "seer": seer,
        "voltage": voltage,
        "zone_count": _extract_zone_count(product, blob=text),
        "heat_pump": heat_pump,
        "refrigerant": refrigerant,
        "stages": specs.get("stages"),
        "motor_type": specs.get("motor_type"),
        "airflow": specs.get("airflow"),
        "model": specs.get("model"),
        "product_type": (_first_str(product, "product_type", "type") or "").strip(),
        "type_key": canonical_key(_first_str(product, "product_type", "type") or ""),
        "vendor_key": canonical_key(_first_str(product, "vendor") or ""),
        "stages_key": canonical_key(specs.get("stages") or ""),
        "motor_type_key": canonical_key(specs.get("motor_type") or ""),
        "refrigerant_key": canonical_key(refrigerant or ""),
        "airflow_key": canonical_key(specs.get("airflow") or ""),
        "function_category_key": canonical_key(specs.get("function_category") or ""),
        "function_category": specs.get("function_category"),
        "_text": text,
    }


def build_match_keywords(product: dict[str, Any]) -> list[str]:
    """Human-readable attributes used for related-product matching."""
    profile = _extract_product_profile(product)
    keywords: list[str] = []

    if profile["btu"] is not None:
        keywords.append(f"BTU: {_format_btu_display(str(profile['btu']))}")
    if profile.get("afue") is not None:
        keywords.append(f"AFUE: {profile['afue']}%")
    if profile["seer"] is not None:
        keywords.append(f"SEER2: {profile['seer']:g}")
    if profile["voltage"] is not None:
        keywords.append(f"Voltage: {profile['voltage']}V")
    if profile.get("stages"):
        keywords.append(f"Stages: {profile['stages']}")
    zone = _format_zone_display(product)
    if zone:
        keywords.append(f"Zone: {zone}")
    kind_label = _KIND_LABELS.get(profile["kind"])
    if kind_label:
        keywords.append(f"Type: {kind_label}")
    elif profile["product_type"]:
        keywords.append(f"Category: {profile['product_type']}")
    if profile["heat_pump"] is True:
        keywords.append("Heat pump")
    elif profile["heat_pump"] is False:
        keywords.append("Cooling only")

    return keywords


def _category_family_key(product_type: str) -> str:
    """Legacy family label derived from folded tokens (tests / debug)."""
    exact = product_type.strip().lower()
    if not exact:
        return ""
    folded = fold_tokens(product_type)
    type_blob = normalize_text(product_type)
    if any(marker in type_blob for marker in _COMPONENT_TYPE_MARKERS):
        return f"exact:{exact}"
    if "multiposition" in folded and folded & {"heatpump", "airhandler"}:
        return "family:multi_position_system"
    if "minisplit" in folded or (
        type_blob == "split heat pump" or type_blob.startswith("split heat pump ")
    ):
        return "family:mini_split_system"
    key = canonical_key(product_type)
    return f"exact:{key or exact}"


def _same_product_category(source_type: str, candidate_type: str) -> bool:
    """True when product_types match via project-wide text_canon folding."""
    return values_similar(source_type, candidate_type)


def _btu_near(source_btu: int, candidate_btu: int | None, candidate_text: str) -> tuple[bool, bool]:
    """Return (is_near, is_exact) for BTU capacity."""
    if candidate_btu is not None:
        if candidate_btu == source_btu:
            return True, True
        if abs(candidate_btu - source_btu) <= _BTU_TOLERANCE:
            return True, False
        return False, False

    if _text_contains_btu(candidate_text, str(source_btu)):
        return True, True
    for delta in range(500, _BTU_TOLERANCE + 1, 500):
        for value in (source_btu - delta, source_btu + delta):
            if value > 0 and _text_contains_btu(candidate_text, str(value)):
                return True, False
    return False, False


def _allows_capacity_variant(
    source_profile: dict[str, Any],
    candidate_profile: dict[str, Any],
) -> bool:
    """True when different tonnage is still a valid related product.

    Same canonical category + same equipment kind → other capacities stay related.
    Mini-splits / PTAC / VTAC stay same-capacity only (cross-brand tonnage match).
    """
    source_kind = source_profile.get("kind") or ""
    candidate_kind = candidate_profile.get("kind") or ""
    if not source_kind or source_kind != candidate_kind:
        return False
    if source_kind in _SAME_CAPACITY_ONLY_KINDS or source_kind.startswith("type:"):
        return False

    source_type = (source_profile.get("product_type") or "").strip()
    candidate_type = (candidate_profile.get("product_type") or "").strip()
    return bool(
        source_type
        and candidate_type
        and _same_product_category(source_type, candidate_type)
    )


def _related_similarity_score(
    source: dict[str, Any],
    candidate: dict[str, Any],
    *,
    source_profile: dict[str, Any] | None = None,
) -> int | None:
    """Score how closely a catalog product resembles the source.

    Returns None when the candidate fails hard gates (wrong equipment kind / capacity).
    """
    source_profile = source_profile or _extract_product_profile(source)
    candidate_profile = _extract_product_profile(candidate)
    candidate_text = candidate_profile.get("_text") or _product_search_text(candidate)
    score = 0

    source_kind = source_profile["kind"]
    candidate_kind = candidate_profile["kind"]

    if source_kind.startswith("type:"):
        if not _same_product_category(
            source_profile["product_type"],
            candidate_profile["product_type"],
        ):
            return None
        score += 20
    else:
        if candidate_kind != source_kind:
            return None
        if source_kind == "component":
            if not _same_product_category(
                source_profile["product_type"],
                candidate_profile["product_type"],
            ):
                return None
        score += 25

    source_btu = source_profile["btu"]
    if source_btu is not None:
        near, exact = _btu_near(source_btu, candidate_profile["btu"], candidate_text)
        if near:
            score += 40 if exact else 28
        elif _allows_capacity_variant(source_profile, candidate_profile):
            # Same equipment line / multi-position family — other tonnages stay related,
            # ranked below near-capacity matches.
            score += 30
        else:
            return None
    elif source_kind.startswith("type:") and source_profile["product_type"]:
        # Non-HVAC catalog items (microwaves, etc.) have no BTU gate; category is the signal.
        score += 40
    elif source_profile["product_type"]:
        score += 15

    if source_profile["seer"] is not None and candidate_profile["seer"] is not None:
        seer_delta = abs(source_profile["seer"] - candidate_profile["seer"])
        if seer_delta == 0:
            score += 18
        elif seer_delta <= 2:
            score += 10

    source_afue = source_profile.get("afue")
    candidate_afue = candidate_profile.get("afue")
    if source_afue is not None and candidate_afue is not None:
        afue_delta = abs(int(source_afue) - int(candidate_afue))
        if afue_delta == 0:
            score += 18
        elif afue_delta <= 4:
            score += 10

    if values_equal(source_profile.get("stages"), candidate_profile.get("stages")):
        score += 8

    if values_equal(source_profile.get("motor_type"), candidate_profile.get("motor_type")):
        score += 8

    if values_equal(source_profile.get("airflow"), candidate_profile.get("airflow")):
        score += 6

    if values_equal(
        source_profile.get("function_category"),
        candidate_profile.get("function_category"),
    ):
        score += 6

    if (
        source_profile["voltage"] is not None
        and candidate_profile["voltage"] is not None
        and source_profile["voltage"] == candidate_profile["voltage"]
    ):
        score += 12

    # Soft signal — prefer matching heat-pump vs cooling-only, but do not hard-reject.
    if (
        source_profile["heat_pump"] is not None
        and candidate_profile["heat_pump"] is not None
    ):
        score += 15 if source_profile["heat_pump"] == candidate_profile["heat_pump"] else -15

    if (
        source_profile["zone_count"] is not None
        and candidate_profile["zone_count"] is not None
    ):
        if source_profile["zone_count"] != candidate_profile["zone_count"]:
            return None
        score += 10

    if values_equal(source_profile.get("refrigerant"), candidate_profile.get("refrigerant")):
        score += 5

    if score < _MIN_RELATED_SCORE:
        return None
    return score


def _matches_same_category_spec(source: dict[str, Any], candidate: dict[str, Any]) -> bool:
    return _related_similarity_score(source, candidate) is not None


def _build_product_lookup_indexes() -> tuple[dict[str, str], dict[str, str]]:
    """Map variant SKU and variant id to parent product id from synced catalog."""
    sku_to_product: dict[str, str] = {}
    variant_to_product: dict[str, str] = {}
    for product in load_all_records("products"):
        product_id = _first_str(product, "id")
        if not product_id:
            continue
        for variant in _variants(product):
            sku = (_first_str(variant, "sku") or "").strip().lower()
            if sku:
                sku_to_product.setdefault(sku, product_id)
            variant_id = _first_str(variant, "id")
            if variant_id:
                variant_to_product[variant_id] = product_id
    return sku_to_product, variant_to_product


def _sku_tokens(sku: str) -> list[str]:
    return [token.strip().lower() for token in re.split(r"[,/\s]+", sku) if token.strip()]


def _extract_model_codes(product: dict[str, Any]) -> set[str]:
    codes: list[str] = []
    for variant in _variants(product):
        sku = _first_str(variant, "sku")
        if not sku:
            continue
        for token in _sku_tokens(sku):
            if len(token) >= 4 and _MODEL_TOKEN_RE.match(token):
                codes.append(token)
    for tag in _string_list(product.get("tags")):
        token = tag.strip()
        if len(token) >= 4 and _MODEL_TOKEN_RE.match(token):
            codes.append(token.lower())
    return set(codes)


def products_bought_together(product_id: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Compatible accessories from Active option sets (SQLite fallback)."""
    recommendations: list[dict[str, Any]] = []
    fetch_limit = None if limit is None else max(limit * 2, limit)
    for edge in accessories_for_product(product_id, limit=fetch_limit):
        product = load_record_by_id("products", edge.accessory_product_id)
        if product is None:
            continue
        recommendations.append(
            {
                "product": product_to_summary(product),
                "order_count": None,
                "reason": f"Compatible: {edge.element_label}",
            }
        )
        if limit is not None and len(recommendations) >= limit:
            break
    return recommendations


def products_same_category(product_id: str, *, limit: int = 8) -> list[dict[str, Any]]:
    product = load_record_by_id("products", product_id.strip())
    if product is None:
        return []

    profile = _extract_product_profile(product)
    if profile["btu"] is None and not profile["product_type"]:
        return []

    scored: list[tuple[int, dict[str, Any]]] = []
    source_profile = profile
    for candidate in load_all_records("products"):
        candidate_id = _first_str(candidate, "id")
        if not candidate_id or candidate_id == product_id:
            continue
        score = _related_similarity_score(product, candidate, source_profile=source_profile)
        if score is None:
            continue
        scored.append((score, product_to_summary(candidate)))

    scored.sort(key=lambda item: (-item[0], item[1].get("title") or ""))
    return [summary for _, summary in scored[:limit]]


def products_same_category_by_brand(
    product_id: str,
    *,
    per_brand_limit: int = 8,
) -> dict[str, Any]:
    """Return related products grouped by vendor, excluding the current product.

    Includes the current vendor (finish/model siblings) and other brands. Related
    means structured similarity (equipment kind + BTU), with SEER / voltage /
    heat-pump / zone as soft boosts — not exact Shopify product_type equality.
    """
    target_id = product_id.strip()
    product = load_record_by_id("products", target_id)
    if product is None:
        return {"category": None, "current_vendor": None, "match_keywords": [], "brands": []}

    category = (_first_str(product, "product_type", "type") or "").strip()
    current_vendor = (_first_str(product, "vendor") or "").strip()
    match_keywords = build_match_keywords(product)
    profile = _extract_product_profile(product)
    if profile["btu"] is None and not category:
        return {
            "category": None,
            "current_vendor": current_vendor or None,
            "match_keywords": match_keywords,
            "brands": [],
        }

    current_vendor_lower = current_vendor.lower()
    by_vendor: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    source_profile = profile

    for candidate in load_all_records("products"):
        candidate_id = _first_str(candidate, "id")
        if not candidate_id or candidate_id == target_id:
            continue
        score = _related_similarity_score(product, candidate, source_profile=source_profile)
        if score is None:
            continue

        vendor = (_first_str(candidate, "vendor") or "Other").strip()
        by_vendor.setdefault(vendor, []).append((score, product_to_summary(candidate)))

    brands = []
    for vendor, scored_products in by_vendor.items():
        scored_products.sort(key=lambda item: (-item[0], item[1].get("title") or ""))
        products = [summary for _, summary in scored_products[:per_brand_limit]]
        if products:
            brands.append({"vendor": vendor, "products": products})

    brands.sort(
        key=lambda item: (
            0 if current_vendor_lower and item["vendor"].lower() == current_vendor_lower else 1,
            -len(item["products"]),
            item["vendor"].lower(),
        )
    )

    return {
        "category": category or None,
        "current_vendor": current_vendor or None,
        "match_keywords": match_keywords,
        "brands": brands,
    }
