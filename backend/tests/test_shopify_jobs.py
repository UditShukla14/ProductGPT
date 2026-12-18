"""Tests for background Shopify sync jobs."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.shopify.jobs import (
    _on_enrich_progress,
    get_sync_job,
    is_sync_running,
    start_product_enrich_job,
    start_sync_job,
)
from app.shopify.service import should_rebuild_product_graph
from app.shopify.storage import upsert_records


@pytest.fixture
def shopify_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.shopify.storage.SHOPIFY_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.shopify.storage._engines", {})
    monkeypatch.setattr("app.shopify.storage._sessions", {})
    monkeypatch.setattr("app.config.settings.shopify_api_base_url", "https://shop.worxstream.io/api/v1")
    monkeypatch.setattr("app.config.settings.shopify_api_token", "test-token")
    monkeypatch.setattr("app.config.settings.shopify_api_shop_domain", "example.myshopify.com")
    monkeypatch.setattr("app.config.settings.shopify_enrich_details", False)
    monkeypatch.setattr("app.shopify.jobs._job.state", "idle")
    monkeypatch.setattr("app.shopify.jobs._job.results", [])
    monkeypatch.setattr("app.shopify.jobs._job.error", None)
    return tmp_path


def test_start_sync_job_runs_in_background(shopify_env, monkeypatch):
    calls: list[str] = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_resource(self, resource):
            if resource == "products":
                yield {"id": "p1", "title": "Product 1"}
            elif resource == "customers":
                yield {"id": "c1", "email": "a@example.com"}
            elif resource == "orders":
                yield {"id": "o1", "name": "#1001"}
            elif resource == "option_sets":
                yield {"id": "42", "name": "HVAC", "status": "Active", "elements": []}

    def fake_sync_resources(client, resources, **kwargs):
        on_start = kwargs.get("on_resource_start")
        results = []
        for resource in resources:
            if on_start:
                on_start(resource)
            calls.append(resource)
            for item in client.iter_resource(resource):
                upsert_records(resource, [item])
            from app.shopify.sync import ResourceSyncResult
            from app.shopify.storage import count_records

            results.append(
                ResourceSyncResult(
                    resource=resource,
                    fetched=1,
                    upserted=1,
                    total_in_db=count_records(resource),
                    status="completed",
                )
            )
        return results

    monkeypatch.setattr("app.shopify.jobs.build_shopify_client", lambda: FakeClient())
    monkeypatch.setattr("app.shopify.jobs.sync_resources", fake_sync_resources)
    monkeypatch.setattr(
        "app.shopify.jobs.finalize_shopify_graph",
        lambda **kwargs: type(
            "FinalizeResult",
            (),
            {"graph_rebuilt": True, "graph_stats": {"node_count": 1, "edge_count": 0}, "accessory_stats": None},
        )(),
    )

    job = start_sync_job(rebuild_graph=True)
    assert job.state == "running"

    deadline = time.time() + 5
    while time.time() < deadline:
        if get_sync_job().state in {"completed", "failed"}:
            break
        time.sleep(0.05)

    final = get_sync_job()
    assert final.state == "completed"
    assert calls == ["products", "customers", "orders", "option_sets"]
    assert final.graph_rebuilt is True
    assert not is_sync_running()


def test_should_rebuild_graph_only_for_products_or_all() -> None:
    assert should_rebuild_product_graph(("option_sets",), True) is False
    assert should_rebuild_product_graph(("customers",), True) is False
    assert should_rebuild_product_graph(("products",), True) is True
    assert should_rebuild_product_graph(("products", "option_sets"), True) is True
    assert should_rebuild_product_graph(
        ("products", "customers", "orders", "option_sets"), True
    ) is True


def test_enrich_progress_updates_job_phase(shopify_env):
    _on_enrich_progress("products", 50, 36875, 40, 1, 9)
    job = get_sync_job()
    assert job.phase == "enriching"
    assert job.current_resource == "products"
    assert job.progress_fetched == 50
    assert job.progress_message is not None
    assert "enriching 50/36,875" in job.progress_message


def test_start_product_enrich_job_runs_in_background(shopify_env, monkeypatch):
    upsert_records("products", [{"id": "p1", "title": "Thin list row"}])
    progress: list[tuple[int, int]] = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_enrich(client, resource, **kwargs):
        on_progress = kwargs.get("on_progress")
        if on_progress:
            on_progress(0, 1, 0, 0, 0)
            on_progress(1, 1, 1, 0, 0)
            progress.append((1, 1))
        from app.shopify.sync import EnrichSummary

        return EnrichSummary(enriched=1, failed=0, skipped=0)

    monkeypatch.setattr("app.shopify.jobs.build_shopify_client", lambda: FakeClient())
    monkeypatch.setattr("app.shopify.jobs.enrich_resource_details", fake_enrich)
    monkeypatch.setattr(
        "app.shopify.jobs.finalize_shopify_graph",
        lambda **kwargs: type(
            "FinalizeResult",
            (),
            {"graph_rebuilt": True, "graph_stats": {"node_count": 1, "edge_count": 0}, "accessory_stats": None},
        )(),
    )
    monkeypatch.setattr("app.shopify.jobs.is_shopify_configured", lambda: True)

    job = start_product_enrich_job(skip_already_enriched=True, rebuild_graph=True)
    assert job.state == "running"
    assert job.phase == "enriching"

    deadline = time.time() + 5
    while time.time() < deadline:
        if get_sync_job().state in {"completed", "failed"}:
            break
        time.sleep(0.05)

    final = get_sync_job()
    assert final.state == "completed"
    assert progress == [(1, 1)]
    assert final.results[0].details_fetched == 1
    assert final.graph_rebuilt is True
    assert not is_sync_running()


def test_start_product_enrich_job_rejects_when_sync_running(shopify_env, monkeypatch):
    monkeypatch.setattr("app.shopify.jobs._job.state", "running")
    with pytest.raises(RuntimeError, match="already running"):
        start_product_enrich_job()


def test_start_sync_job_rejects_when_already_running(shopify_env, monkeypatch):
    monkeypatch.setattr("app.shopify.jobs._job.state", "running")
    with pytest.raises(RuntimeError, match="already running"):
        start_sync_job()
