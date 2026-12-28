from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from backend.app.api.dependencies import (
    require_owned_conversation,
    require_owned_dataset,
)
from backend.app.db.database import get_db
from backend.app.db.models import Conversation, Dataset
from backend.app.services import conversations


class ConversationResponse(BaseModel):
    id: int
    dataset_id: int
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class MessageCreate(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class MessageResponse(BaseModel):
    id: int
    conversation_id: int
    role: str
    content: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


router = APIRouter(tags=["conversations"])


@router.post(
    "/datasets/{dataset_id}/conversations",
    response_model=ConversationResponse,
    status_code=201,
)
def create_conversation(
    dataset: Dataset = Depends(require_owned_dataset), db: Session = Depends(get_db)
):
    return conversations.create_conversation(db, dataset_id=dataset.id)


@router.get(
    "/datasets/{dataset_id}/conversations", response_model=list[ConversationResponse]
)
def list_conversations(
    dataset: Dataset = Depends(require_owned_dataset), db: Session = Depends(get_db)
):
    return conversations.list_conversations(db, dataset_id=dataset.id)


@router.get("/conversations/{conversation_id}", response_model=ConversationResponse)
def get_conversation(conversation: Conversation = Depends(require_owned_conversation)):
    return conversation


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageResponse,
    status_code=201,
)
def create_message(
    payload: MessageCreate,
    conversation: Conversation = Depends(require_owned_conversation),
    db: Session = Depends(get_db),
):
    return conversations.create_message(
        db, conversation_id=conversation.id, role=payload.role, content=payload.content
    )


@router.get(
    "/conversations/{conversation_id}/messages", response_model=list[MessageResponse]
)
def list_messages(
    conversation: Conversation = Depends(require_owned_conversation),
    db: Session = Depends(get_db),
):
    return conversations.list_messages(db, conversation_id=conversation.id)
