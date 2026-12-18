"""Tests for adaptive Worxstream rate limiting."""

from __future__ import annotations

import threading
import time

import pytest

from app.shopify.client import ShopifyApiClient


def test_adaptive_rate_limit_lowers_rpm_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    client = ShopifyApiClient(
        base_url="https://shop.worxstream.io/api/v1",
        token="test-token",
        shop_domain="example.myshopify.com",
        requests_per_minute=40,
    )
    calls = {"n": 0}

    class FakeResponse:
        status_code = 429
        headers = {"Retry-After": "30"}

        @staticmethod
        def raise_for_status() -> None:
            raise RuntimeError("429")

    def fake_request(method, url, params=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeResponse()
        return type(
            "Ok",
            (),
            {
                "status_code": 200,
                "json": staticmethod(
                    lambda: {"success": True, "data": [], "pagination": {"has_next_page": False}}
                ),
                "raise_for_status": staticmethod(lambda: None),
            },
        )()

    monkeypatch.setattr(client._client, "request", fake_request)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    client.fetch_page("products")
    assert client.requests_per_minute == 30


def test_rate_limit_lock_is_thread_safe() -> None:
    client = ShopifyApiClient(
        base_url="https://shop.worxstream.io/api/v1",
        token="test-token",
        shop_domain="example.myshopify.com",
        requests_per_minute=60,
    )
    errors: list[str] = []

    def worker() -> None:
        try:
            for _ in range(20):
                client._record_request()
        except Exception as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)
        assert not thread.is_alive()

    assert errors == []
    assert len(client._request_times) == 80
