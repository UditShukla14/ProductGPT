"""HTTP client for the Worxstream Shopify REST API with cursor pagination and rate limiting."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Callable, Iterator, Literal

import httpx

logger = logging.getLogger(__name__)

ResourceName = Literal["products", "customers", "orders", "option_sets"]

# Worxstream list paths (hyphenated for option-sets).
_RESOURCE_PATHS: dict[ResourceName, str] = {
    "products": "products",
    "customers": "customers",
    "orders": "orders",
    "option_sets": "option-sets",
}


class ShopifyApiError(RuntimeError):
    pass


class ShopifyAuthError(ShopifyApiError):
    pass


def normalize_bearer_token(token: str) -> str:
    value = token.strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


def normalize_shop_domain(shop_domain: str) -> str:
    value = shop_domain.strip()
    if value.startswith("https://"):
        value = value[8:]
    if value.startswith("http://"):
        value = value[7:]
    return value.rstrip("/")


class ShopifyApiClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        shop_domain: str,
        *,
        page_limit: int = 0,
        requests_per_minute: int = 100,
        timeout_seconds: float = 60.0,
        max_retries: int = 5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = normalize_bearer_token(token)
        self.shop_domain = normalize_shop_domain(shop_domain)
        self.page_limit = page_limit
        self.requests_per_minute = requests_per_minute
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self._request_times: deque[float] = deque()
        self._rate_lock = threading.Lock()
        self._configured_rpm = max(requests_per_minute, 1)
        self._min_rpm = 15
        if not self.token:
            raise ValueError("Shopify API token is required (SHOPIFY_API_TOKEN)")
        if not self.shop_domain:
            raise ValueError("Shop domain is required (SHOPIFY_API_SHOP_DOMAIN)")
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(15.0, timeout_seconds)),
            headers=self._headers(),
        )

    def __enter__(self) -> ShopifyApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Shop-Domain": self.shop_domain,
        }

    def verify_connection(self) -> dict[str, Any]:
        """Test API auth by fetching the first products page."""
        payload = self.fetch_page("products")
        items = extract_list_items("products", payload)
        pagination = payload.get("pagination") or {}
        return {
            "ok": True,
            "shop_domain": self.shop_domain,
            "sample_count": len(items),
            "has_next_page": bool(pagination.get("has_next_page")),
        }

    def _adapt_rate_limit(self, retry_after: float) -> None:
        """Slow down after Worxstream 429 to avoid repeated 30s penalties."""
        with self._rate_lock:
            new_rpm = max(self._min_rpm, int(self.requests_per_minute * 0.75))
            if new_rpm < self.requests_per_minute:
                logger.warning(
                    "Shopify API 429 — reducing client rate from %s to %s req/min (Retry-After=%.1fs)",
                    self.requests_per_minute,
                    new_rpm,
                    retry_after,
                )
                self.requests_per_minute = new_rpm

    def _wait_for_rate_limit(self) -> None:
        while True:
            sleep_for = 0.0
            with self._rate_lock:
                now = time.monotonic()
                window_start = now - 60.0
                while self._request_times and self._request_times[0] < window_start:
                    self._request_times.popleft()

                if len(self._request_times) >= self.requests_per_minute:
                    sleep_for = 60.0 - (now - self._request_times[0]) + 0.05
                else:
                    return
            if sleep_for > 0:
                logger.debug("Rate limit reached; sleeping %.2fs", sleep_for)
                time.sleep(sleep_for)

    def _record_request(self) -> None:
        with self._rate_lock:
            self._request_times.append(time.monotonic())

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        attempt = 0
        rate_limit_waits = 0
        max_rate_limit_waits = 500

        while True:
            self._wait_for_rate_limit()
            self._record_request()
            try:
                response = self._client.request(
                    method,
                    url,
                    params=params,
                )
            except httpx.ConnectError as exc:
                host = httpx.URL(self.base_url).host or self.base_url
                raise RuntimeError(
                    f"Could not connect to Shopify API at {host}. "
                    "Check SHOPIFY_API_BASE_URL and network access."
                ) from exc
            except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, httpx.ConnectTimeout) as exc:
                attempt += 1
                if attempt > self.max_retries:
                    raise RuntimeError(
                        f"Shopify API timed out after {self.max_retries} retries: {method} {url}"
                    ) from exc
                sleep_for = min(2**attempt, 30)
                logger.warning(
                    "Shopify API timeout (%s) on %s %s; retrying in %.1fs (%s/%s)",
                    type(exc).__name__,
                    method,
                    path,
                    sleep_for,
                    attempt,
                    self.max_retries,
                )
                time.sleep(sleep_for)
                continue

            if response.status_code == 401:
                raise ShopifyAuthError(
                    "Shopify API rejected credentials. Verify SHOPIFY_API_TOKEN "
                    f"(Authorization: Bearer) and SHOPIFY_API_SHOP_DOMAIN "
                    f"(X-Shop-Domain: {self.shop_domain}) in backend/.env"
                )

            if response.status_code == 403:
                detail = _extract_error_message(response)
                raise ShopifyAuthError(
                    f"Shopify API access denied for shop '{self.shop_domain}'. {detail}"
                )

            if response.status_code == 429:
                rate_limit_waits += 1
                if rate_limit_waits > max_rate_limit_waits:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                sleep_for = float(retry_after) if retry_after else min(2 ** min(rate_limit_waits, 5), 30)
                self._adapt_rate_limit(sleep_for)
                logger.warning(
                    "Shopify API rate limited (429); retrying in %.1fs (%s/%s)",
                    sleep_for,
                    rate_limit_waits,
                    max_rate_limit_waits,
                )
                time.sleep(sleep_for)
                continue

            if response.status_code >= 500:
                attempt += 1
                if attempt > self.max_retries:
                    response.raise_for_status()
                sleep_for = min(2**attempt, 30)
                logger.warning(
                    "Shopify API server error (%s); retrying in %.1fs",
                    response.status_code,
                    sleep_for,
                )
                time.sleep(sleep_for)
                continue

            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise RuntimeError(f"Expected JSON object from {url}, got {type(payload).__name__}")
            _validate_success(payload)
            attempt = 0
            return payload

    def _resource_path(self, resource: ResourceName) -> str:
        return _RESOURCE_PATHS.get(resource, resource)

    def fetch_page(
        self,
        resource: ResourceName,
        *,
        after: str | None = None,
        page: int | None = None,
        resource_id: str | None = None,
    ) -> dict[str, Any]:
        path = self._resource_path(resource)
        if resource_id:
            return self._request("GET", f"/{path}/{resource_id}")

        params: dict[str, Any] = {}
        if self.page_limit > 0:
            params["limit"] = self.page_limit
        if after:
            params["after"] = after
        if page is not None and page > 1:
            params["page"] = page
        return self._request("GET", f"/{path}", params=params or None)

    def iter_resource(
        self,
        resource: ResourceName,
        *,
        on_page: Callable[[int, int, dict[str, Any]], None] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Paginate a resource list.

        Supports cursor pagination (`has_next_page` + `end_cursor`) and
        page-number pagination (`has_more` + `current_page`) used by option-sets.
        """
        after: str | None = None
        prev_cursor: str | None = None
        prev_page_number: int | None = None
        page_number = 1
        page = 0
        total = 0
        max_pages = 10_000
        while True:
            page += 1
            if page > max_pages:
                logger.error(
                    "Shopify %s pagination aborted after %s pages (%s records) — exceeded safety limit",
                    resource,
                    page,
                    total,
                )
                break
            payload = self.fetch_page(resource, after=after, page=page_number)
            items = extract_list_items(resource, payload)
            total += len(items)
            pagination = payload.get("pagination") or {}
            has_next_cursor = bool(pagination.get("has_next_page"))
            has_more_pages = bool(pagination.get("has_more"))
            logger.info(
                "Shopify %s page %s: %s items (%s total so far, has_next=%s, has_more=%s)",
                resource,
                page,
                len(items),
                total,
                has_next_cursor,
                has_more_pages,
            )
            if on_page is not None:
                on_page(page, total, pagination)
            yield from items

            if has_next_cursor:
                next_cursor = pagination.get("end_cursor")
                if not next_cursor:
                    logger.warning(
                        "Shopify %s page %s: has_next_page=true but end_cursor missing — stopping",
                        resource,
                        page,
                    )
                    break
                if len(items) == 0:
                    logger.warning(
                        "Shopify %s page %s: empty page with has_next_page=true — stopping",
                        resource,
                        page,
                    )
                    break
                if next_cursor == prev_cursor:
                    logger.warning(
                        "Shopify %s page %s: end_cursor did not advance (%s) — stopping to avoid loop",
                        resource,
                        page,
                        next_cursor,
                    )
                    break
                prev_cursor = next_cursor
                after = next_cursor
                continue

            if has_more_pages:
                if len(items) == 0:
                    logger.warning(
                        "Shopify %s page %s: empty page with has_more=true — stopping",
                        resource,
                        page,
                    )
                    break
                current = pagination.get("current_page")
                try:
                    next_page_number = int(current) + 1 if current is not None else page_number + 1
                except (TypeError, ValueError):
                    next_page_number = page_number + 1
                if prev_page_number is not None and next_page_number <= prev_page_number:
                    logger.warning(
                        "Shopify %s page %s: page number did not advance (%s) — stopping",
                        resource,
                        page,
                        next_page_number,
                    )
                    break
                prev_page_number = page_number
                page_number = next_page_number
                after = None
                continue

            break
        logger.info("Shopify %s pagination complete: %s records", resource, total)

    def fetch_detail(self, resource: ResourceName, resource_id: str) -> dict[str, Any]:
        payload = self.fetch_page(resource, resource_id=resource_id)
        return extract_single_item(payload)


def _validate_success(payload: dict[str, Any]) -> None:
    if payload.get("success") is False:
        message = payload.get("message") or "Shopify API request failed"
        raise ShopifyApiError(str(message))


def _extract_error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            message = payload.get("message")
            if message:
                return str(message)
    except ValueError:
        pass
    return response.text[:300] or f"HTTP {response.status_code}"


def extract_list_items(resource: ResourceName, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Worxstream list envelope: { success, data: [...], pagination }."""
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]

    for key in (resource, "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]

    return []


def extract_single_item(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse Worxstream single-resource envelope: { success, data: { ... } }."""
    data = payload.get("data")
    if isinstance(data, dict):
        return data

    for key in ("product", "customer", "order", "option_set"):
        value = payload.get(key)
        if isinstance(value, dict):
            return value

    return payload
