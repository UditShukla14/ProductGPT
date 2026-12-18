"""Tests for accessory category bucketing (one-per-category bought_together)."""

from __future__ import annotations

from app.services.product_graph_public import _accessory_category_key


def test_accessory_category_collapses_furnaces_and_coils() -> None:
    keys = [
        _accessory_category_key(
            label="Furnace",
            product_type="Gas Furnace",
            title="Goodman 80% AFUE Gas Furnace Nine Speed ECM, Single Stage, GR9S800603AN",
        ),
        _accessory_category_key(
            label="Furnace",
            product_type="Gas Furnace",
            title="Goodman 80% AFUE Gas Furnace Multi Speed ECM, Single Stage, GR9S800603BN",
        ),
        _accessory_category_key(
            label="Coil",
            product_type="Evaporator Coil",
            title="Goodman 2.0 Ton Cased Horizontal Evaporator R-32 Coil with TXV 17.5 Inches, CHPTA2426B3",
        ),
        _accessory_category_key(
            label="Coil",
            product_type="Evaporator Coil",
            title="Goodman CAPTA2422A3 2 Ton Cased Evaporator Coil R-32 TXV Up/Down",
        ),
        _accessory_category_key(
            label="Lineset",
            product_type="Accessory",
            title="Lineset, 1/2 in Insulation, 3/8 in x 7/8 in, 30 ft LG LS38781230",
        ),
        _accessory_category_key(
            label="Pad",
            product_type="Accessory",
            title="EL3232-3 PADS | PRICE | Pad, Lightweight, Polystyrene, Gray",
        ),
        _accessory_category_key(
            label="Disconnect",
            product_type="Accessory",
            title="60 Amp Non-Fused Disconnect, DISC60",
        ),
    ]
    assert keys.count("furnace") == 2
    assert keys.count("coil") == 2
    assert keys.count("lineset") == 1
    assert keys.count("pad") == 1
    assert keys.count("disconnect") == 1
    assert len(set(keys)) == 5


def test_unique_option_labels_still_bucket_by_title_kind() -> None:
    """When each option uses a unique label, still collapse by product kind."""
    a = _accessory_category_key(
        label="GR9S800603AN",
        product_type="Gas Furnace",
        title="Goodman 80% AFUE Gas Furnace Nine Speed ECM, Single Stage, GR9S800603AN",
    )
    b = _accessory_category_key(
        label="GR9S800603BN",
        product_type="Gas Furnace",
        title="Goodman 80% AFUE Gas Furnace Multi Speed ECM, Single Stage, GR9S800603BN",
    )
    assert a == b == "furnace"
