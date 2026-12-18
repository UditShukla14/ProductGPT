"""Project-wide text canonicalization for field matching."""

from __future__ import annotations

from app.text_canon import (
    canonical_key,
    fold_tokens,
    normalize_text,
    token_similarity,
    values_equal,
    values_similar,
)


def test_normalize_strips_punctuation_and_case():
    assert normalize_text("Multi-Position  Hyper  Heat!") == "multi position hyper heat"


def test_product_type_variants_match_across_formatting():
    a = "Multi position Hyper Heat Pump"
    b = "Multi-Position Air Handler Hyper Heat"
    c = "Multi-Position Air Handler Heat Pump"
    assert "pump" not in fold_tokens(a)
    assert values_similar(a, b)
    assert values_similar(a, c)
    assert not values_similar(a, "Multi-Position Air Handler Indoor Unit")
    assert not values_similar(a, "Multi-Position Electric Heater Kits")


def test_scalar_fields_equal_after_folding():
    assert values_equal("Single Stage", "single-stage")
    assert values_equal("R-32", "R32")
    assert values_equal("R-410A", "r 410a")
    assert values_equal("Café", "Cafe")
    assert values_equal("Two Stage", "2-stage")
    assert values_equal("Two Stage", "two stage")
    assert not values_equal("Single Stage", "Two Stage")
    assert not values_equal("", "Single Stage")


def test_mini_split_type_variants():
    assert values_similar(
        "Mini Split Heat Pump System",
        "Mini-Split Inverter AC Heat Pump System",
    )


def test_canonical_key_stable():
    assert canonical_key("MULTI-POSITION  hyper   heat  pump") == canonical_key(
        "Multi position Hyper Heat Pump"
    )


def test_token_similarity_bounds():
    assert token_similarity("Microwave", "Microwave") == 1.0
    assert token_similarity("Condenser", "Coil") == 0.0
