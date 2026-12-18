"""MongoDB client for chat turns and like/dislike feedback."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote_plus, urlsplit, urlunsplit

from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import settings

logger = logging.getLogger(__name__)

CHAT_FEEDBACK_COLLECTION = "chat_feedback"


_PLACEHOLDER_PASSWORDS = frozenset(
    {"password", "<password>", "your-password", "changeme", "*****"}
)


def _usable_secret(value: str | None) -> str:
    """Empty if missing or a UI mask like *****."""
    text = (value or "").strip()
    if not text or set(text) == {"*"} or text.lower() in _PLACEHOLDER_PASSWORDS:
        return ""
    return text


def build_mongodb_uri(uri: str, user: str = "", password: str = "") -> str:
    """Insert user/password into a URI that does not already contain real credentials."""
    cleaned = uri.strip()
    user = user.strip()
    password = _usable_secret(password)
    if not user or not password:
        return cleaned
    parts = urlsplit(cleaned)
    if parts.username and _usable_secret(parts.password):
        return cleaned
    host = parts.hostname or ""
    netloc = f"{quote_plus(user)}:{quote_plus(password)}@{host}"
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def mongodb_auth_ready(uri: str, user: str = "", password: str = "") -> bool:
    """True when the URI already has a user or MONGODB_USER + PASSWORD are set."""
    parts = urlsplit(uri.strip())
    if parts.username and _usable_secret(parts.password):
        return True
    return bool(user.strip() and _usable_secret(password))


def mongodb_client_kwargs(uri: str, user: str = "", password: str = "") -> dict[str, Any]:
    """Auth kwargs when the URI does not already include a real password."""
    parts = urlsplit(uri.strip())
    if parts.username and _usable_secret(parts.password):
        return {}
    user = ((parts.username or "") or user).strip()
    password = _usable_secret(password)
    if not user or not password:
        return {}
    return {
        "username": user,
        "password": password,
        "authSource": "admin",
    }


class MongoStore:
    def __init__(self) -> None:
        self._client: MongoClient | None = None
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return settings.mongodb_enabled

    def connect(self) -> bool:
        if not self.enabled:
            self.last_error = "MongoDB is disabled (MONGODB_ENABLED=false)."
            return False
        if self._client is not None:
            return True
        if not mongodb_auth_ready(
            settings.mongodb_uri,
            settings.mongodb_user,
            settings.mongodb_password,
        ):
            self.last_error = (
                "MongoDB credentials are not set. Add MONGODB_USER and "
                "MONGODB_PASSWORD to the host .env (DigitalOcean user is usually "
                "doadmin), then recreate the backend container."
            )
            logger.error(self.last_error)
            return False
        try:
            client: MongoClient = MongoClient(
                build_mongodb_uri(
                    settings.mongodb_uri,
                    settings.mongodb_user,
                    settings.mongodb_password,
                ),
                serverSelectionTimeoutMS=10000,
                retryWrites=False,
                **mongodb_client_kwargs(
                    settings.mongodb_uri,
                    settings.mongodb_user,
                    settings.mongodb_password,
                ),
            )
            db = client[settings.mongodb_database]
            db.command("ping")
            auth_info = db.command("connectionStatus").get("authInfo") or {}
            if not auth_info.get("authenticatedUsers"):
                client.close()
                self.last_error = (
                    "MongoDB ping succeeded but login failed. Check MONGODB_USER "
                    "and MONGODB_PASSWORD (authSource=admin)."
                )
                logger.error(self.last_error)
                return False
            self._client = client
            self.last_error = None
            self._ensure_indexes()
            return True
        except Exception as exc:
            self.last_error = f"MongoDB connection failed: {exc}"
            logger.exception("MongoDB connection failed")
            if self._client is not None:
                self._client.close()
                self._client = None
            return False

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    @property
    def is_connected(self) -> bool:
        return self._client is not None

    @property
    def db(self) -> Database:
        if self._client is None:
            raise RuntimeError("MongoDB is not connected")
        return self._client[settings.mongodb_database]

    def collection(self, name: str) -> Collection:
        return self.db[name]

    def _ensure_indexes(self) -> None:
        try:
            col = self.collection(CHAT_FEEDBACK_COLLECTION)
            col.create_index("created_at")
            col.create_index("product_id")
            col.create_index("rating")
        except PyMongoError:
            logger.exception("Failed to create MongoDB indexes")


mongo_client = MongoStore()
