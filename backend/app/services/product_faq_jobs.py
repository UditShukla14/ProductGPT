"""Background ProductGraph FAQ enrichment job."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from app.config import settings
from app.services.product_faq import (
    ProductFaqUnavailableError,
    count_faq_status,
    enrich_product_faqs,
    estimate_cost_usd,
    get_faq_usage,
    reset_faq_usage,
)

logger = logging.getLogger(__name__)

JobState = Literal["idle", "running", "completed", "failed"]


@dataclass
class FaqEnrichJob:
    state: JobState = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    phase: str | None = None
    error: str | None = None
    force: bool = False
    limit: int | None = None
    product_id: str | None = None
    progress_current: int = 0
    progress_total: int = 0
    progress_message: str | None = None
    enriched: int = 0
    failed_count: int = 0
    failed_items: list[dict[str, str]] = field(default_factory=list)
    with_faq: int = 0
    product_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = None
    model: str | None = None


_lock = threading.Lock()
_job = FaqEnrichJob()
_thread: threading.Thread | None = None


def get_faq_enrich_job() -> FaqEnrichJob:
    with _lock:
        return FaqEnrichJob(
            state=_job.state,
            started_at=_job.started_at,
            finished_at=_job.finished_at,
            phase=_job.phase,
            error=_job.error,
            force=_job.force,
            limit=_job.limit,
            product_id=_job.product_id,
            progress_current=_job.progress_current,
            progress_total=_job.progress_total,
            progress_message=_job.progress_message,
            enriched=_job.enriched,
            failed_count=_job.failed_count,
            failed_items=list(_job.failed_items),
            with_faq=_job.with_faq,
            product_count=_job.product_count,
            input_tokens=_job.input_tokens,
            output_tokens=_job.output_tokens,
            estimated_cost_usd=_job.estimated_cost_usd,
            model=_job.model,
        )


def is_faq_enrich_running() -> bool:
    with _lock:
        return _job.state == "running"


def _usage_updates() -> dict[str, Any]:
    usage = get_faq_usage()
    return {
        "input_tokens": usage["input_tokens"],
        "output_tokens": usage["output_tokens"],
        "estimated_cost_usd": estimate_cost_usd(usage["input_tokens"], usage["output_tokens"]),
    }


def _set_job(**updates: Any) -> None:
    with _lock:
        for key, value in updates.items():
            setattr(_job, key, value)


def _on_progress(message: str) -> None:
    current = 0
    total = 0
    queued_match = re.search(r"Queued ([\d,]+) product", message)
    if queued_match:
        total = int(queued_match.group(1).replace(",", ""))
    elif message.startswith("[") and "/" in message.split("]", 1)[0]:
        header = message.split("]", 1)[0][1:]
        try:
            current_str, total_str = header.split("/", 1)
            current = int(current_str)
            total = int(total_str)
        except ValueError:
            pass
    updates: dict[str, Any] = {"progress_message": message}
    if total > 0 and "Queued " not in message:
        updates["progress_total"] = total
    if "done [" in message or "failed [" in message:
        with _lock:
            if "done [" in message:
                _job.enriched += 1
                _job.with_faq += 1
            elif "failed [" in message:
                _job.failed_count += 1
            _job.progress_current = _job.enriched + _job.failed_count
            updates["enriched"] = _job.enriched
            updates["failed_count"] = _job.failed_count
            updates["with_faq"] = _job.with_faq
            updates["progress_current"] = _job.progress_current
            if updates.get("progress_total", 0) == 0 and _job.progress_total > 0:
                updates["progress_total"] = _job.progress_total
    elif total > 0 and "Queued " in message:
        updates["progress_total"] = total
    elif current > 0 and total > 0:
        updates["progress_current"] = current
        updates["progress_total"] = total
    updates.update(_usage_updates())
    _set_job(**updates)


def _run_faq_enrich_job(
    *,
    force: bool,
    limit: int | None,
    product_id: str | None,
    delay_seconds: float,
) -> None:
    try:
        try:
            coverage = count_faq_status(sample_limit=0)
            _set_job(
                product_count=int(coverage["product_count"]),
                with_faq=int(coverage["with_faq"]),
            )
        except Exception:
            logger.exception("FAQ coverage bootstrap failed; continuing with cached counts")

        _set_job(phase="generating", progress_message="Starting Claude FAQ generation…")
        result = enrich_product_faqs(
            force=force,
            product_id=product_id,
            limit=limit,
            delay_seconds=delay_seconds,
            on_progress=_on_progress,
        )
        _set_job(
            state="completed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            progress_current=result.get("targeted", 0),
            progress_total=result.get("targeted", 0),
            progress_message="Done",
            enriched=int(result.get("enriched", 0)),
            failed_count=len(result.get("failed") or []),
            failed_items=list(result.get("failed") or []),
            **_usage_updates(),
        )
    except Exception as exc:
        logger.exception("FAQ enrichment job failed")
        _set_job(
            state="failed",
            finished_at=datetime.now(timezone.utc),
            phase=None,
            error=str(exc),
        )


def start_faq_enrich_job(
    *,
    force: bool = False,
    limit: int | None = None,
    product_id: str | None = None,
    delay_seconds: float = 0.5,
) -> FaqEnrichJob:
    global _thread

    if not settings.anthropic_api_key.strip():
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not configured. Set it in backend/.env to generate FAQs."
        )

    with _lock:
        if _job.state == "running":
            raise RuntimeError("FAQ enrichment is already running on the server")

    from app.shopify.jobs import is_sync_running

    if is_sync_running():
        raise RuntimeError(
            "A Shopify sync is running. Wait for it to finish before starting FAQ generation "
            "(concurrent Neo4j writes can deadlock)."
        )

    with _lock:
        previous_product_count = _job.product_count
        previous_with_faq = _job.with_faq

    with _lock:
        _job.state = "running"
        _job.started_at = datetime.now(timezone.utc)
        _job.finished_at = None
        _job.phase = "starting"
        _job.error = None
        _job.force = force
        _job.limit = limit
        _job.product_id = product_id
        _job.progress_current = 0
        _job.progress_total = 0
        _job.progress_message = "Starting FAQ enrichment…"
        _job.enriched = 0
        _job.failed_count = 0
        _job.failed_items = []
        _job.with_faq = previous_with_faq
        _job.product_count = previous_product_count
        _job.input_tokens = 0
        _job.output_tokens = 0
        _job.estimated_cost_usd = None
        _job.model = settings.anthropic_model
    reset_faq_usage()

    _thread = threading.Thread(
        target=_run_faq_enrich_job,
        kwargs={
            "force": force,
            "limit": limit,
            "product_id": product_id,
            "delay_seconds": max(delay_seconds, 0.0),
        },
        name="faq-enrich",
        daemon=True,
    )
    _thread.start()
    return get_faq_enrich_job()


def get_faq_coverage() -> dict[str, int]:
    with _lock:
        if _job.state == "running":
            product_count = _job.product_count
            with_faq = _job.with_faq
            return {
                "product_count": product_count,
                "with_faq": with_faq,
                "without_faq": max(product_count - with_faq, 0),
            }
    try:
        status = count_faq_status(sample_limit=0)
        return {
            "product_count": int(status["product_count"]),
            "with_faq": int(status["with_faq"]),
            "without_faq": int(status["without_faq"]),
        }
    except Exception:
        logger.exception("FAQ coverage count failed")
        return {"product_count": 0, "with_faq": 0, "without_faq": 0}
