"""Resolve coil and furnace cabinet widths from model numbers."""

import re

from sqlalchemy.orm import Session

from app.models.hvac_system import HvacSystem

# Goodman cased-coil cabinet letter immediately before the trailing revision digit(s).
# Example: CHPTA3630B3 → B → 17.5"
COIL_CABINET_LETTER_PATTERN = re.compile(r"([ABCD])\d*$", re.IGNORECASE)

COIL_CABINET_LETTER_WIDTHS: dict[str, str] = {
    "A": "14",
    "B": "17.5",
    "C": "21",
    "D": "24",
}


def normalize_width(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().rstrip('"').strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    if number.is_integer():
        return str(int(number))
    return format(number, "g")


def coil_width_from_model(model: str | None) -> str | None:
    """Map Goodman coil cabinet letter (A/B/C/D) before revision digits to inches.

    A=14, B=17.5, C=21, D=24. Digits earlier in the model (capacity/size codes)
    are not cabinet width.
    """
    if not model:
        return None
    match = COIL_CABINET_LETTER_PATTERN.search(model.strip())
    if not match:
        return None
    return COIL_CABINET_LETTER_WIDTHS.get(match.group(1).upper())


def resolve_furnace_width(
    furnace_model: str | None, sku_widths: dict[str, str] | None = None
) -> str | None:
    if not furnace_model:
        return None
    sku_widths = sku_widths or {}
    return sku_widths.get(furnace_model.strip().upper())


def apply_widths_to_system(
    system: HvacSystem,
    sku_widths: dict[str, str] | None = None,
) -> bool:
    changed = False
    coil_width = coil_width_from_model(system.coil_model_revision)
    if coil_width and system.coil_width != coil_width:
        system.coil_width = coil_width
        changed = True

    furnace_model = (system.furnace_model_revision or "").strip()
    furnace_width = resolve_furnace_width(furnace_model, sku_widths)
    if furnace_width and system.furnace_width != furnace_width:
        system.furnace_width = furnace_width
        changed = True

    return changed


def apply_widths_to_systems(db: Session) -> int:
    updated = 0
    for system in db.query(HvacSystem).all():
        if apply_widths_to_system(system):
            updated += 1
    db.flush()
    return updated
