import logging

from app.main import QuietPollingAccessFilter, _configure_app_logging


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=message,
        args=(),
        exc_info=None,
    )


def test_quiet_access_filter_skips_health_and_status() -> None:
    filt = QuietPollingAccessFilter()
    assert filt.filter(_record('127.0.0.1:1 - "GET /api/v1/health HTTP/1.1" 200 OK')) is False
    assert filt.filter(_record('172.18.0.4:1 - "GET /api/v1/shopify/sync/status HTTP/1.1" 200 OK')) is False
    assert filt.filter(_record('172.18.0.4:1 - "GET /api/v1/shopify/faq/status HTTP/1.1" 200 OK')) is False


def test_quiet_access_filter_keeps_sync_and_product_traffic() -> None:
    filt = QuietPollingAccessFilter()
    assert filt.filter(_record("Shopify API rate limited (429); retrying in 11.0s")) is True
    assert filt.filter(
        _record('172.18.0.4:1 - "GET /api/v1/public/shopify/products/1 HTTP/1.1" 200 OK')
    ) is True


def test_configure_app_logging_enables_info() -> None:
    _configure_app_logging()
    app_log = logging.getLogger("app")
    assert app_log.level == logging.INFO
    assert app_log.propagate is False
    assert any(isinstance(handler, logging.StreamHandler) for handler in app_log.handlers)
