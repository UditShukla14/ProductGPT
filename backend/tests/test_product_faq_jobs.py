"""Tests for background FAQ enrichment jobs."""

from __future__ import annotations

import time

import pytest

from app.services.product_faq_jobs import get_faq_enrich_job, is_faq_enrich_running, start_faq_enrich_job


@pytest.fixture
def faq_job_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.config.settings.anthropic_api_key", "test-key")
    monkeypatch.setattr("app.services.product_faq_jobs._job.state", "idle")
    monkeypatch.setattr("app.services.product_faq_jobs._job.error", None)
    monkeypatch.setattr("app.shopify.jobs._job.state", "idle")
    monkeypatch.setattr(
        "app.services.product_faq_jobs.count_faq_status",
        lambda **kwargs: {"product_count": 10, "with_faq": 2, "without_faq": 8},
    )


def test_start_faq_enrich_job_runs_in_background(faq_job_env, monkeypatch):
    progress: list[str] = []

    def fake_enrich(**kwargs):
        on_progress = kwargs.get("on_progress")
        if on_progress:
            on_progress("Queued 2 product(s) for FAQ enrichment")
            on_progress("[1/2] generating [p1] Test product")
            on_progress("[1/2] done [p1] (6 faqs) Test product")
            on_progress("[2/2] generating [p2] Other product")
            on_progress("[2/2] done [p2] (6 faqs) Other product")
        return {
            "targeted": 2,
            "enriched": 2,
            "skipped": 0,
            "failed": [],
            "with_faq": 4,
            "product_count": 10,
        }

    monkeypatch.setattr("app.services.product_faq_jobs.enrich_product_faqs", fake_enrich)

    job = start_faq_enrich_job(limit=2)
    assert job.state in {"running", "completed"}

    deadline = time.time() + 5
    while time.time() < deadline:
        if get_faq_enrich_job().state in {"completed", "failed"}:
            break
        time.sleep(0.05)

    final = get_faq_enrich_job()
    assert final.state == "completed"
    assert final.enriched == 2
    assert final.progress_total == 2
    assert final.failed_items == []
    assert not is_faq_enrich_running()


def test_start_faq_enrich_job_stores_failed_items(faq_job_env, monkeypatch):
    def fake_enrich(**kwargs):
        on_progress = kwargs.get("on_progress")
        if on_progress:
            on_progress("Queued 2 product(s) for FAQ enrichment")
            on_progress("[1/2] failed [p1] API error")
        return {
            "targeted": 2,
            "enriched": 1,
            "skipped": 0,
            "failed": [
                {"id": "p1", "sku": "SKU-1", "title": "Bad product", "error": "API error"},
            ],
            "with_faq": 3,
            "product_count": 10,
        }

    monkeypatch.setattr("app.services.product_faq_jobs.enrich_product_faqs", fake_enrich)

    start_faq_enrich_job(limit=2)

    deadline = time.time() + 5
    while time.time() < deadline:
        if get_faq_enrich_job().state in {"completed", "failed"}:
            break
        time.sleep(0.05)

    final = get_faq_enrich_job()
    assert final.state == "completed"
    assert final.failed_count == 1
    assert final.failed_items == [
        {"id": "p1", "sku": "SKU-1", "title": "Bad product", "error": "API error"},
    ]


def test_get_faq_coverage_uses_cached_counts_while_running(faq_job_env, monkeypatch):
    from app.services import product_faq_jobs

    monkeypatch.setattr(
        "app.services.product_faq_jobs.count_faq_status",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("count_faq_status should not run")),
    )

    with product_faq_jobs._lock:
        product_faq_jobs._job.state = "running"
        product_faq_jobs._job.product_count = 100
        product_faq_jobs._job.with_faq = 42

    coverage = product_faq_jobs.get_faq_coverage()
    assert coverage == {"product_count": 100, "with_faq": 42, "without_faq": 58}

    with product_faq_jobs._lock:
        product_faq_jobs._job.state = "idle"


def test_start_faq_enrich_job_rejects_when_sync_running(faq_job_env, monkeypatch):
    monkeypatch.setattr("app.shopify.jobs._job.state", "running")
    with pytest.raises(RuntimeError, match="Shopify sync is running"):
        start_faq_enrich_job()
