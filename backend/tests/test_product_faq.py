"""Tests for product FAQ parsing helpers (no Neo4j/Claude required)."""

from __future__ import annotations

import json

import pytest

from app.services.product_faq import (
    _format_tonnage_label,
    _parse_claude_faq_response,
    _parse_faq_content,
    _serialize_faq_items,
    build_example_questions,
)


def test_parse_faq_content_from_json_string() -> None:
    raw = _serialize_faq_items(
        [
            {"question": "What is the capacity?", "answer": "60,000 BTU."},
            {"question": "What AFUE?", "answer": "80% AFUE."},
        ]
    )
    items = _parse_faq_content(raw)
    assert len(items) == 2
    assert items[0]["question"] == "What is the capacity?"
    assert items[1]["answer"] == "80% AFUE."


def test_parse_faq_content_drops_incomplete_pairs() -> None:
    items = _parse_faq_content(
        [
            {"question": "Q1", "answer": "A1"},
            {"question": "Missing answer"},
            {"answer": "Missing question"},
            {"question": "  ", "answer": "blank"},
        ]
    )
    assert items == [{"question": "Q1", "answer": "A1"}]


def test_parse_claude_faq_response_object() -> None:
    text = """
    {
      "faqs": [
        {"question": "Q1", "answer": "A1"},
        {"question": "Q2", "answer": "A2"},
        {"question": "Q3", "answer": "A3"},
        {"question": "Q4", "answer": "A4"},
        {"question": "Q5", "answer": "A5"}
      ]
    }
    """
    items = _parse_claude_faq_response(text)
    assert len(items) == 5


def test_parse_claude_faq_response_fenced_and_capped() -> None:
    faqs = [{"question": f"Q{i}", "answer": f"A{i}"} for i in range(1, 9)]
    payload = '{"faqs":' + _serialize_faq_items(faqs) + "}"
    text = f"```json\n{payload}\n```"
    items = _parse_claude_faq_response(text)
    assert len(items) == 6
    assert items[0]["question"] == "Q1"
    assert items[-1]["question"] == "Q6"


def test_parse_claude_faq_response_too_few() -> None:
    with pytest.raises(ValueError, match="at least 5"):
        _parse_claude_faq_response(
            '{"faqs":[{"question":"Q1","answer":"A1"},{"question":"Q2","answer":"A2"}]}'
        )


def test_format_tonnage_label() -> None:
    assert _format_tonnage_label(24_000) == "2-ton"
    assert _format_tonnage_label(30_000) == "2.5-ton"
    assert _format_tonnage_label(None) is None


def test_build_example_questions_from_specs() -> None:
    questions = build_example_questions(
        {
            "title": "Mitsubishi 2 Ton 20 SEER2 Heat Pump",
            "vendor": "Mitsubishi",
            "product_type": "Heat Pumps",
            "sku": "MXZ-2C20NA3",
            "specs": {
                "model": "MXZ-2C20NA3",
                "btu": 24000,
                "seer": 20,
                "refrigerant": "R-32",
                "voltage": "208/230",
            },
        }
    )
    assert len(questions) == 4
    assert questions[0] == "What are the key specs for model MXZ-2C20NA3?"
    assert "20 SEER2" in questions[1]
    assert "2-ton" in questions[2] and "24,000 BTU" in questions[2]
    assert "R-32" in questions[3]
    assert not any("warranty" in q.lower() for q in questions)
    assert not any("save me per year" in q.lower() for q in questions)
    assert not any("ZIP" in q for q in questions)


def test_build_example_questions_furnace_afue() -> None:
    questions = build_example_questions(
        {
            "title": "80% AFUE Gas Furnace",
            "vendor": "Daikin",
            "product_type": "Furnaces",
            "specs": {"model": "GM9S800403AN", "afue": 80, "btu": 60000},
        }
    )
    assert 1 <= len(questions) <= 4
    assert any("GM9S800403AN" in q for q in questions)
    assert any("80%" in q and "AFUE" in q for q in questions)
    assert not any("warranty" in q.lower() for q in questions)


def test_build_example_questions_uses_faq_and_accessories() -> None:
    questions = build_example_questions(
        {
            "title": "Accessory Kit",
            "product_type": "Accessories",
            "specs": {},
        },
        faq_items=[
            {"question": "Does this kit include mounting hardware?", "answer": "Yes."},
            {"question": "What is the finish color?", "answer": "White."},
        ],
        accessory_labels=["Thermostat", "Line set"],
    )
    assert len(questions) == 4
    assert any("Thermostat" in q and "Line set" in q for q in questions)
    assert "Does this kit include mounting hardware?" in questions
    assert "What is the finish color?" in questions


def test_build_example_questions_empty_context() -> None:
    questions = build_example_questions(None)
    assert questions == []


def test_is_vendor_excluded_from_faq() -> None:
    from app.services.product_faq import _is_vendor_excluded_from_faq

    assert _is_vendor_excluded_from_faq("Rheem")
    assert _is_vendor_excluded_from_faq(" RHEEM ")
    assert not _is_vendor_excluded_from_faq("Daikin")
    assert not _is_vendor_excluded_from_faq(None)


def test_parse_claude_faq_response_repairs_inch_quotes() -> None:
    broken = """
    {
      "faqs": [
        {"question": "Q1", "answer": "A1"},
        {"question": "Q2", "answer": "A2"},
        {"question": "Q3", "answer": "A3"},
        {"question": "Q4", "answer": "A4"},
        {"question": "Q5", "answer": "The coil width is 21" upflow."}
      ]
    }
  """
    items = _parse_claude_faq_response(broken)
    assert len(items) == 5
    assert "21 in." in items[4]["answer"]


def test_repair_faq_json_text_trailing_comma() -> None:
    from app.services.product_faq import _repair_faq_json_text

    repaired = _repair_faq_json_text('{"faqs":[{"question":"Q","answer":"A"},]}')
    parsed = json.loads(repaired)
    assert len(parsed["faqs"]) == 1


def test_build_example_questions_title_only() -> None:
    questions = build_example_questions(
        {"title": "Generic Wall Plate", "product_type": "Accessories", "specs": {}}
    )
    assert questions == ["What are the key specs for Generic Wall Plate?"]
    questions = build_example_questions(
        {"title": "Generic Wall Plate", "product_type": "Accessories", "specs": {}}
    )
    assert questions == ["What are the key specs for Generic Wall Plate?"]


def test_enrich_product_faqs_runs_in_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    from app.services.product_faq import enrich_product_faqs

    active = 0
    peak = 0
    lock = threading.Lock()

    targets = [
        {"id": f"p{i}", "node_id": f"product:p{i}", "title": f"Product {i}"}
        for i in range(1, 7)
    ]

    monkeypatch.setattr(
        "app.services.product_faq.list_products_for_faq_enrichment",
        lambda **kwargs: list(targets),
    )

    def fake_context(product_id: str):
        return {
            "id": product_id,
            "title": f"Product {product_id}",
            "sku": f"SKU-{product_id}",
            "specs": {},
        }

    def fake_generate(context):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return [{"question": f"Q{i}", "answer": f"A{i}"} for i in range(1, 6)]

    monkeypatch.setattr("app.services.product_faq.build_product_faq_context", fake_context)
    monkeypatch.setattr("app.services.product_faq.generate_faq_with_claude", fake_generate)
    monkeypatch.setattr("app.services.product_faq.set_product_faq", lambda *args, **kwargs: 1)

    result = enrich_product_faqs(concurrency=3, delay_seconds=0)

    assert result["targeted"] == 6
    assert result["enriched"] == 6
    assert result["failed"] == []
    assert peak >= 2


def test_enrich_product_faqs_collects_failed_skus(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.product_faq import enrich_product_faqs

    targets = [{"id": "p1", "node_id": "product:p1", "title": "Good"}]

    monkeypatch.setattr(
        "app.services.product_faq.list_products_for_faq_enrichment",
        lambda **kwargs: list(targets),
    )
    monkeypatch.setattr(
        "app.services.product_faq.build_product_faq_context",
        lambda product_id: {
            "id": product_id,
            "title": "Good",
            "sku": "GOOD-SKU",
            "specs": {},
        },
    )
    monkeypatch.setattr(
        "app.services.product_faq.generate_faq_with_claude",
        lambda context: (_ for _ in ()).throw(RuntimeError("rate limited")),
    )

    result = enrich_product_faqs(concurrency=1, delay_seconds=0)

    assert result["enriched"] == 0
    assert len(result["failed"]) == 1
    assert result["failed"][0]["sku"] == "GOOD-SKU"
    assert "rate limited" in result["failed"][0]["error"]


def test_faq_prompt_is_compact_and_bounded() -> None:
    from app.services.product_faq import build_faq_user_prompt

    prompt = build_faq_user_prompt(
        {
            "id": "1",
            "handle": "h",
            "status": "active",
            "title": "Goodman 3 Ton",
            "description": "<p>" + "x" * 5000 + "</p>",
            "notes": "n" * 5000,
            "tags": [f"t{i}" for i in range(30)],
            "specs": {"seer": "14.3", "voltage": "", "btu": 36000},
        }
    )
    assert "handle:" not in prompt and "status:" not in prompt and "<p>" not in prompt
    assert "seer: 14.3" in prompt and "voltage" not in prompt
    assert len(prompt) < 2400


def test_faq_request_rejects_thin_products() -> None:
    from app.services.product_faq import build_faq_request_params

    with pytest.raises(ValueError, match="insufficient"):
        build_faq_request_params({"title": "Wall Plate", "specs": {}})
    params = build_faq_request_params({"title": "Unit", "specs": {"seer": "15"}})
    assert params["max_tokens"] <= 800


def test_usage_tracking_and_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.services import product_faq as pf

    monkeypatch.setattr(pf.settings, "anthropic_model", "claude-haiku-4-5")
    pf.reset_faq_usage()
    pf._record_usage(SimpleNamespace(input_tokens=1_000, output_tokens=500))
    pf._record_usage(SimpleNamespace(input_tokens=1_000, output_tokens=500))
    usage = pf.get_faq_usage()
    assert usage == {"input_tokens": 2_000, "output_tokens": 1_000, "requests": 2}
    # 2000*$1/M + 1000*$5/M = $0.007 ; batch is half
    assert pf.estimate_cost_usd(2_000, 1_000) == pytest.approx(0.007)
    assert pf.estimate_cost_usd(2_000, 1_000, batch=True) == pytest.approx(0.0035)
    monkeypatch.setattr(pf.settings, "anthropic_model", "unknown-model")
    assert pf.estimate_cost_usd(1, 1) is None


def test_customer_angles_are_data_gated_and_rotate() -> None:
    from app.services.product_faq import build_faq_user_prompt, select_customer_angles

    base = {"title": "Goodman Air Conditioner", "product_type": "Air Conditioner"}
    full = {**base, "id": "1", "specs": {"btu": 36000, "seer": 14, "refrigerant": "R-32", "voltage": "208/230"}}
    bare = {**base, "id": "2", "specs": {"btu": 36000}}

    full_angles = select_customer_angles(full)
    bare_angles = select_customer_angles(bare)
    assert any("refrigerant" in a for a in full_angles)
    assert not any("refrigerant" in a or "electrical" in a for a in bare_angles)

    # Sibling SKUs with identical data should not all lead with the same angle.
    leads = {
        select_customer_angles({**full, "id": str(i)})[0] for i in range(20)
    }
    assert len(leads) > 1
    assert "Customer angles:" in build_faq_user_prompt(full)
