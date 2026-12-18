"""Chat like/dislike feedback stored in Mongo (in-memory collection in tests)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from pymongo.errors import PyMongoError

from app.mongo import build_mongodb_uri, mongodb_auth_ready, mongodb_client_kwargs
from app.schemas.chat import ChatFeedbackRequest
from app.services.chat.agent import _done_event
from app.services.chat.feedback import (
    ChatFeedbackUnavailableError,
    get_chat_feedback,
    persist_chat_turn,
    set_chat_rating,
)


class FakeCollection:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def update_one(self, filt: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> None:
        key = filt["_id"]
        existing = self.docs.get(key)
        if existing is None:
            if not upsert:
                return
            doc: dict[str, Any] = {"_id": key}
            doc.update(update.get("$setOnInsert") or {})
            doc.update(update.get("$set") or {})
            self.docs[key] = doc
            return
        existing.update(update.get("$set") or {})

    def find_one(self, filt: dict[str, Any]) -> dict[str, Any] | None:
        doc = self.docs.get(filt["_id"])
        return dict(doc) if doc is not None else None


class FakeMongo:
    def __init__(self, collection: FakeCollection) -> None:
        self._collection = collection
        self.is_connected = True
        self.last_error: str | None = None

    def connect(self) -> bool:
        return True

    def collection(self, _name: str) -> FakeCollection:
        return self._collection


class DownMongo:
    is_connected = False
    last_error = "MongoDB is not available in tests"

    def connect(self) -> bool:
        return False


@pytest.fixture
def fake_mongo(monkeypatch: pytest.MonkeyPatch) -> FakeCollection:
    collection = FakeCollection()
    monkeypatch.setattr("app.services.chat.feedback.mongo_client", FakeMongo(collection))
    return collection


def test_mongodb_auth_ready_requires_user_and_password() -> None:
    uri = (
        "mongodb://db-mongodb-nyc1-38465-99d2dc59.mongo.ondigitalocean.com:27017/"
        "?tls=true&authSource=admin"
    )
    assert mongodb_auth_ready(uri) is False
    assert mongodb_auth_ready(uri, "doadmin", "") is False
    assert mongodb_auth_ready(uri, "doadmin", "s3cret") is True
    assert mongodb_auth_ready("mongodb://doadmin:s3cret@host:27017/") is True
    assert mongodb_auth_ready(
        "mongodb+srv://doadmin:*****@db-mongodb-nyc1-38465-c4ba6c32.mongo.ondigitalocean.com/?authSource=admin"
    ) is False
    assert mongodb_auth_ready(
        "mongodb+srv://doadmin:*****@host/?authSource=admin",
        "doadmin",
        "s3cret",
    ) is True


def test_mongodb_client_kwargs_use_admin_auth_source() -> None:
    uri = "mongodb://host:27017/?tls=true"
    assert mongodb_client_kwargs(uri, "doadmin", "s3cret") == {
        "username": "doadmin",
        "password": "s3cret",
        "authSource": "admin",
    }
    assert mongodb_client_kwargs("mongodb://doadmin:s3cret@host:27017/") == {}
    # Username in URI without password still takes MONGODB_PASSWORD.
    assert mongodb_client_kwargs(
        "mongodb://doadmin@host:27017/", "ignored", "s3cret"
    ) == {
        "username": "doadmin",
        "password": "s3cret",
        "authSource": "admin",
    }


def test_build_mongodb_uri_injects_credentials() -> None:
    uri = (
        "mongodb://db-mongodb-nyc1-38465-99d2dc59.mongo.ondigitalocean.com:27017/"
        "?tls=true&authSource=admin"
    )
    built = build_mongodb_uri(uri, "doadmin", "s3cret")
    assert built.startswith("mongodb://doadmin:s3cret@")
    assert "db-mongodb-nyc1-38465-99d2dc59.mongo.ondigitalocean.com:27017" in built
    assert "tls=true" in built
    assert "authSource=admin" in built


def test_build_mongodb_uri_keeps_existing_credentials() -> None:
    uri = "mongodb://already:there@host:27017/"
    assert build_mongodb_uri(uri, "doadmin", "s3cret") == uri
    assert build_mongodb_uri(uri, "", "") == uri


def test_done_event_includes_message_id() -> None:
    frame = _done_event("abc-123", ok=True)
    assert "event: done" in frame
    assert '"message_id": "abc-123"' in frame
    assert '"ok": true' in frame


def test_feedback_request_accepts_like_and_dislike() -> None:
    assert ChatFeedbackRequest(rating="like").rating == "like"
    assert ChatFeedbackRequest(rating="dislike", product_id="99").product_id == "99"


def test_feedback_request_rejects_invalid_rating() -> None:
    with pytest.raises(ValidationError):
        ChatFeedbackRequest(rating="love")  # type: ignore[arg-type]


def test_persist_then_like(fake_mongo: FakeCollection) -> None:
    persist_chat_turn(
        message_id="m1",
        user_message="What SEER is this?",
        assistant_message="15.2 SEER2.",
        product_id="123",
        source="internal",
    )
    result = set_chat_rating("m1", "like")
    assert result["message_id"] == "m1"
    assert result["rating"] == "like"
    assert result["product_id"] == "123"
    assert result["rated_at"] is not None
    stored = fake_mongo.docs["m1"]
    assert stored["user_message"] == "What SEER is this?"
    assert stored["assistant_message"] == "15.2 SEER2."


def test_persist_does_not_clobber_existing_rating(fake_mongo: FakeCollection) -> None:
    set_chat_rating("m2", "dislike", product_id="55")
    persist_chat_turn(
        message_id="m2",
        user_message="hello",
        assistant_message="hi",
        product_id="55",
        source="public",
    )
    stored = fake_mongo.docs["m2"]
    assert stored["rating"] == "dislike"
    assert stored["user_message"] == "hello"
    assert stored["source"] == "public"


def test_clear_rating_keeps_turn(fake_mongo: FakeCollection) -> None:
    persist_chat_turn(
        message_id="m3",
        user_message="q",
        assistant_message="a",
        product_id=None,
        source="internal",
    )
    set_chat_rating("m3", "like")
    cleared = set_chat_rating("m3", None)
    assert cleared["rating"] is None
    assert cleared["rated_at"] is None
    stored = fake_mongo.docs["m3"]
    assert stored["assistant_message"] == "a"


def test_get_feedback_missing(fake_mongo: FakeCollection) -> None:
    assert get_chat_feedback("missing") is None


def test_store_feedback_includes_pymongo_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class BoomCollection(FakeCollection):
        def update_one(self, *args: Any, **kwargs: Any) -> None:
            raise PyMongoError("This MongoDB deployment does not support retryable writes")

    monkeypatch.setattr(
        "app.services.chat.feedback.mongo_client",
        FakeMongo(BoomCollection()),
    )
    with pytest.raises(ChatFeedbackUnavailableError, match="retryable writes"):
        set_chat_rating("m-err", "like")


def test_rating_unavailable_without_mongo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.chat.feedback.mongo_client", DownMongo())
    with pytest.raises(ChatFeedbackUnavailableError):
        set_chat_rating("m4", "like")


def test_persist_skips_when_mongo_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.chat.feedback.mongo_client", DownMongo())
    persist_chat_turn(
        message_id="m5",
        user_message="q",
        assistant_message="a",
        product_id=None,
        source="internal",
    )
