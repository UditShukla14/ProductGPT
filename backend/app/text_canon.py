"""Project-wide canonicalization for catalog / graph string matching.

Use these helpers whenever comparing free-text Shopify (or other source) field
values for equality or relatedness — product_type, vendor, stages, motor_type,
refrigerant, function_category, tags, titles, etc.

Do not add per-SKU or per-category string edge cases in callers; extend the
shared phrase/synonym tables here instead.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _strip_accents(text: str) -> str:
    """Café → Cafe so accented vendors/titles match ASCII spellings."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))

# Tokens ignored for matching (articles, boilerplate).
STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "or",
        "the",
        "for",
        "with",
        "of",
        "to",
        "in",
        "on",
        "ac",
        "hvac",
        "system",
        "systems",
        "complete",
        "full",
        "set",
        "kits",
        "kit",
        "only",
        "unit",
        "units",
    }
)

# Longer phrases first so compounds do not leave orphan fragments.
PHRASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("split", "heat", "pump"), "heatpump"),
    (("hyper", "heat", "pump"), "heatpump"),
    (("hyper", "heating"), "hyperheat"),
    (("hyper", "heat"), "hyperheat"),
    (("multi", "position"), "multiposition"),
    (("mini", "split"), "minisplit"),
    (("heat", "pump"), "heatpump"),
    (("air", "handler"), "airhandler"),
    (("outdoor", "unit"), "outdoorunit"),
    (("indoor", "unit"), "indoorunit"),
    (("wall", "unit"), "wallunit"),
    (("gas", "furnace"), "gasfurnace"),
    (("electric", "furnace"), "electricfurnace"),
    (("single", "stage"), "singlestage"),
    (("two", "stage"), "twostage"),
    (("2", "stage"), "twostage"),
    (("variable", "speed"), "variablespeed"),
    (("multi", "speed"), "multispeed"),
    (("r", "32"), "r32"),
    (("r", "410a"), "r410a"),
    (("r", "454b"), "r454b"),
)

# Orphan fragments covered once a compound token is present.
FRAGMENT_OF: dict[str, frozenset[str]] = {
    "heatpump": frozenset({"heat", "pump", "hyper", "hyperheat"}),
    "hyperheat": frozenset({"hyper", "heat"}),
    "multiposition": frozenset({"multi", "position"}),
    "minisplit": frozenset({"mini", "split"}),
    "airhandler": frozenset({"air", "handler"}),
    "outdoorunit": frozenset({"outdoor", "unit"}),
    "indoorunit": frozenset({"indoor", "unit"}),
    "wallunit": frozenset({"wall", "unit"}),
    "gasfurnace": frozenset({"gas", "furnace"}),
    "electricfurnace": frozenset({"electric", "furnace"}),
    "singlestage": frozenset({"single", "stage"}),
    "twostage": frozenset({"two", "stage", "2"}),
    "variablespeed": frozenset({"variable", "speed"}),
    "multispeed": frozenset({"multi", "speed"}),
    "r32": frozenset({"r", "32"}),
    "r410a": frozenset({"r", "410a"}),
    "r454b": frozenset({"r", "454b"}),
}

# Spelling / marketing variants → one token.
SYNONYMS: dict[str, str] = {
    "ductless": "minisplit",
    "ducted": "ducted",
    "hyperheat": "heatpump",
    "packaged": "package",
    "inverter": "inverter",
    "ss": "singlestage",
    "2stage": "twostage",
    "twostage": "twostage",
    "vs": "variablespeed",
    "ecm": "ecm",
    "psc": "psc",
    "cafe": "cafe",
    "café": "cafe",
    "ge": "ge",
    "r-32": "r32",
    "r-410a": "r410a",
    "r-454b": "r454b",
}

# Multi-token fields (categories, titles): Jaccard gate.
SIMILARITY_THRESHOLD = 0.5
MIN_SHARED_TOKENS = 2


def as_text(value: Any) -> str:
    """Coerce a field value to a stripped string (None/empty → "")."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Keep ints as digit strings (stages "2", voltage 230).
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value).strip()
    text = str(value).strip()
    return text


def normalize_text(value: Any) -> str:
    """Lowercase + strip accents + replace non-alphanumerics with spaces."""
    text = _strip_accents(as_text(value)).lower()
    if not text:
        return ""
    return _NON_ALNUM_RE.sub(" ", text).strip()


def _collapse_phrases(tokens: list[str]) -> list[str]:
    if not tokens:
        return []
    out: list[str] = []
    i = 0
    while i < len(tokens):
        matched = False
        for phrase, replacement in PHRASES:
            n = len(phrase)
            if tokens[i : i + n] == list(phrase):
                out.append(replacement)
                i += n
                matched = True
                break
        if not matched:
            out.append(tokens[i])
            i += 1
    return out


def fold_tokens(value: Any) -> frozenset[str]:
    """Canonical token set for any free-text field value."""
    raw = normalize_text(value)
    if not raw:
        return frozenset()

    collapsed = _collapse_phrases(raw.split())
    folded: set[str] = set()
    for token in collapsed:
        if token in STOPWORDS:
            continue
        # Synonym table keys may include hyphenated forms before normalize;
        # tokens here are already alnum-only, so also try raw synonym lookup.
        mapped = SYNONYMS.get(token, token)
        if not mapped or mapped in STOPWORDS:
            continue
        folded.add(mapped)

    covered: set[str] = set()
    for token in folded:
        covered |= FRAGMENT_OF.get(token, frozenset())
    if covered:
        folded -= covered
    return frozenset(folded)


def canonical_key(value: Any) -> str:
    """Stable sorted key for equality checks after folding."""
    return " ".join(sorted(fold_tokens(value)))


def token_similarity(left: Any, right: Any) -> float:
    """Jaccard similarity of folded tokens (0..1)."""
    a = fold_tokens(left)
    b = fold_tokens(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return len(a & b) / len(a | b)


def values_equal(left: Any, right: Any) -> bool:
    """True when two field values match after canonical folding.

    Use for scalar-ish fields: vendor, stages, motor_type, refrigerant,
    airflow, function_category, status labels, etc.
    """
    a = as_text(left)
    b = as_text(right)
    if not a or not b:
        return False
    if a.lower() == b.lower():
        return True
    key_a = canonical_key(a)
    key_b = canonical_key(b)
    return bool(key_a) and key_a == key_b


def values_similar(
    left: Any,
    right: Any,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    min_shared: int = MIN_SHARED_TOKENS,
) -> bool:
    """True when multi-token fields are the same category / near-duplicate.

    Use for product_type, title families, tag blobs — not for short enums
    where `values_equal` is enough.
    """
    a = as_text(left)
    b = as_text(right)
    if not a or not b:
        return False
    if a.lower() == b.lower():
        return True

    tokens_a = fold_tokens(a)
    tokens_b = fold_tokens(b)
    if not tokens_a or not tokens_b:
        return False
    if tokens_a == tokens_b:
        return True

    shared = len(tokens_a & tokens_b)
    # Single-token fields (e.g. "Microwave"): equality-only via canonical_key.
    if len(tokens_a) == 1 and len(tokens_b) == 1:
        return False
    if shared < min_shared and not (len(tokens_a) == 1 or len(tokens_b) == 1):
        return False
    # Allow 1 shared token when both sides are single-token and equal — handled above.
    if shared < 1:
        return False
    if min(len(tokens_a), len(tokens_b)) == 1:
        # "Microwave" vs "Countertop Microwave Oven" → containment-style.
        return tokens_a <= tokens_b or tokens_b <= tokens_a
    return shared / len(tokens_a | tokens_b) >= threshold
