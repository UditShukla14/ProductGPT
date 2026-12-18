"""Strip pricing and truncate payloads before sending tool results to Claude."""

from __future__ import annotations

from typing import Any

PRICE_KEY_FRAGMENTS = (
    "price",
    "cost",
    "msrp",
    "amount",
    "subtotal",
    "total_price",
    "unit_price",
    "compare_at",
    "discount",
    "tax",
    "money",
    "currency",
)

MAX_LIST_ITEMS = 8
MAX_BOUGHT_TOGETHER_ITEMS = 24
MAX_STRING_LEN = 500
MAX_NOTES_LEN = 20_000
MAX_JSON_CHARS = 24_000
LONG_TEXT_KEYS = frozenset({"notes", "faq", "question", "answer"})
LONG_LIST_KEYS = frozenset({"bought_together", "compatible_accessories"})


def _is_price_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in PRICE_KEY_FRAGMENTS)


def _truncate_string(value: str, *, key: str | None = None) -> str:
    limit = MAX_NOTES_LEN if key in LONG_TEXT_KEYS else MAX_STRING_LEN
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def sanitize_for_chat(value: Any, *, _depth: int = 0, key: str | None = None) -> Any:
    """Recursively drop price/money fields and bound payload size."""
    if _depth > 8:
        return None

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for item_key, item in value.items():
            if _is_price_key(str(item_key)):
                continue
            # Drop bulky raw dumps that are not useful for chat grounding.
            if item_key in {"raw_json", "all_fields", "accessories"}:
                continue
            cleaned[item_key] = sanitize_for_chat(item, _depth=_depth + 1, key=str(item_key))
        return cleaned

    if isinstance(value, list):
        max_items = MAX_BOUGHT_TOGETHER_ITEMS if key in LONG_LIST_KEYS else MAX_LIST_ITEMS
        return [
            sanitize_for_chat(item, _depth=_depth + 1, key=key)
            for item in value[:max_items]
        ]

    if isinstance(value, str):
        return _truncate_string(value, key=key)

    return value


def truncate_json_text(text: str, *, max_chars: int = MAX_JSON_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"
