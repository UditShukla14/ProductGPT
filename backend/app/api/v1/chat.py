from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.chat import ChatFeedbackRequest, ChatFeedbackResponse, ChatMessageRequest
from app.services.chat.feedback import (
    ChatFeedbackUnavailableError,
    get_chat_feedback,
    set_chat_rating,
)
from app.services.chat.stream import stream_chat_messages

router = APIRouter(prefix="/chat", tags=["chat"])


def _feedback_http_error(exc: ChatFeedbackUnavailableError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@router.post("/messages")
def post_chat_message(
    payload: ChatMessageRequest, db: Session = Depends(get_db)
) -> StreamingResponse:
    """Internal/UI Claude chat (SSE).

    Optional `product_id`: product-scoped when set; general HVAC/Shopify mode when omitted.
    The final `done` SSE event includes `message_id` for like/dislike feedback.
    """
    return stream_chat_messages(db, payload, source="internal")


@router.post(
    "/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Like or dislike a chat response",
)
def post_chat_feedback(
    message_id: UUID, payload: ChatFeedbackRequest
) -> ChatFeedbackResponse:
    try:
        doc = set_chat_rating(
            str(message_id), payload.rating, product_id=payload.product_id
        )
    except ChatFeedbackUnavailableError as exc:
        raise _feedback_http_error(exc) from exc
    return ChatFeedbackResponse(**doc)


@router.delete(
    "/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Clear like/dislike on a chat response",
)
def delete_chat_feedback(message_id: UUID) -> ChatFeedbackResponse:
    try:
        doc = set_chat_rating(str(message_id), None)
    except ChatFeedbackUnavailableError as exc:
        raise _feedback_http_error(exc) from exc
    return ChatFeedbackResponse(**doc)


@router.get(
    "/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    summary="Get like/dislike for a chat response",
)
def get_chat_message_feedback(message_id: UUID) -> ChatFeedbackResponse:
    try:
        doc = get_chat_feedback(str(message_id))
    except ChatFeedbackUnavailableError as exc:
        raise _feedback_http_error(exc) from exc
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found")
    return ChatFeedbackResponse(**doc)
