"""Tests for Goodman coil cabinet-letter → width mapping."""

from app.services.width_resolution import coil_width_from_model, normalize_width


def test_coil_width_from_cabinet_letter() -> None:
    assert coil_width_from_model("CHPTA1822A3") == "14"
    assert coil_width_from_model("CHPTA3630B3") == "17.5"
    assert coil_width_from_model("CHPTA3630C3") == "21"
    assert coil_width_from_model("CHPTA6030D3") == "24"
    assert coil_width_from_model("capta6030d4") == "24"


def test_coil_width_ignores_capacity_digits() -> None:
    # Old heuristic would read "30" / "26"; cabinet letter B → 17.5
    assert coil_width_from_model("CHPTA3026B3") == "17.5"
    assert coil_width_from_model("CHPTA4830C3") == "21"


def test_coil_width_unknown_or_empty() -> None:
    assert coil_width_from_model(None) is None
    assert coil_width_from_model("") is None
    assert coil_width_from_model("GSXN402410") is None
    assert coil_width_from_model("GR9S960805CN") is None


def test_normalize_width_keeps_half_inch() -> None:
    assert normalize_width('17.5"') == "17.5"
    assert normalize_width("21") == "21"
