from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ChatRating = Literal["like", "dislike"]


class ChatHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=8000)


class ChatMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[ChatHistoryMessage] = Field(default_factory=list, max_length=20)
    product_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "Optional Shopify product id. When set, chat is scoped to that product; "
            "when omitted, general HVAC/Shopify catalog tools are available."
        ),
    )


class ChatFeedbackRequest(BaseModel):
    rating: ChatRating
    product_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional Shopify product id for the turn being rated.",
    )


class ChatFeedbackResponse(BaseModel):
    message_id: str
    rating: ChatRating | None = None
    product_id: str | None = None
    created_at: datetime | None = None
    rated_at: datetime | None = None
