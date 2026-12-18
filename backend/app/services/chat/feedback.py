"""Persist chat turns and like/dislike ratings in MongoDB."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal

from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from app.mongo import CHAT_FEEDBACK_COLLECTION, mongo_client

logger = logging.getLogger(__name__)

ChatRating = Literal["like", "dislike"]


class ChatFeedbackUnavailableError(RuntimeError):
    """Raised when MongoDB is required for a feedback write but is offline."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _get_collection() -> Collection:
    if not mongo_client.is_connected and not mongo_client.connect():
        raise ChatFeedbackUnavailableError(
            mongo_client.last_error
            or "MongoDB is not available. Check MONGODB_URI / MONGODB_USER / MONGODB_PASSWORD."
        )
    return mongo_client.collection(CHAT_FEEDBACK_COLLECTION)


def _doc_to_public(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "message_id": str(doc.get("_id") or ""),
        "rating": doc.get("rating"),
        "product_id": doc.get("product_id"),
        "created_at": doc.get("created_at"),
        "rated_at": doc.get("rated_at"),
    }


def persist_chat_turn(
    *,
    message_id: str,
    user_message: str,
    assistant_message: str,
    product_id: str | None,
    source: str,
) -> None:
    """Best-effort insert of a completed chat turn. Never raises to the SSE path."""
    if not mongo_client.is_connected:
        logger.warning("Skipping chat persist; MongoDB is not connected")
        return
    try:
        collection = mongo_client.collection(CHAT_FEEDBACK_COLLECTION)
        now = _utcnow()
        collection.update_one(
            {"_id": message_id},
            {
                "$set": {
                    "user_message": user_message,
                    "assistant_message": assistant_message,
                    "product_id": product_id,
                    "source": source,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "rating": None,
                    "rated_at": None,
                    "created_at": now,
                },
            },
            upsert=True,
        )
    except PyMongoError:
        logger.exception("Failed to persist chat turn %s", message_id)


def set_chat_rating(
    message_id: str,
    rating: ChatRating | None,
    *,
    product_id: str | None = None,
) -> dict[str, Any]:
    collection = _get_collection()
    now = _utcnow()
    update: dict[str, Any] = {
        "$set": {
            "rating": rating,
            "rated_at": now if rating is not None else None,
            "updated_at": now,
        },
        "$setOnInsert": {
            "created_at": now,
            "user_message": None,
            "assistant_message": None,
            "source": None,
            "product_id": None,
        },
    }
    if product_id:
        update["$set"]["product_id"] = product_id
        del update["$setOnInsert"]["product_id"]

    try:
        collection.update_one({"_id": message_id}, update, upsert=True)
        doc = collection.find_one({"_id": message_id})
    except PyMongoError as exc:
        logger.exception("Failed to store chat feedback %s", message_id)
        raise ChatFeedbackUnavailableError(
            f"Failed to store chat feedback: {exc}"
        ) from exc

    if doc is None:
        raise ChatFeedbackUnavailableError("Chat feedback was not stored")
    return _doc_to_public(doc)


def get_chat_feedback(message_id: str) -> dict[str, Any] | None:
    collection = _get_collection()
    try:
        doc = collection.find_one({"_id": message_id})
    except PyMongoError as exc:
        logger.exception("Failed to load chat feedback %s", message_id)
        raise ChatFeedbackUnavailableError(f"Failed to load chat feedback: {exc}") from exc
    if doc is None:
        return None
    return _doc_to_public(doc)
