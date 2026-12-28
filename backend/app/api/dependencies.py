from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from backend.app.core.security import decode_access_token
from backend.app.db.database import get_db
from backend.app.db.models import Conversation, Dataset, User
from backend.app.services import conversations, datasets


def get_current_user(
    authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> User:
    unauthorised = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if authorization is None:
        raise unauthorised

    scheme, _, token = authorization.partition(" ")

    if scheme.lower() != "bearer" or not token:
        raise unauthorised
    try:
        user_id = decode_access_token(token)
    except Exception:
        raise unauthorised

    user = db.get(User, user_id)

    if user is None or not user.is_active:
        raise unauthorised

    return user


def require_owned_dataset(
    dataset_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dataset:
    dataset = datasets.get_owned_dataset(
        db, dataset_id=dataset_id, owner_id=current_user.id
    )
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    return dataset


def require_owned_conversation(
    conversation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Conversation:
    conversation = conversations.get_owned_conversation(
        db, conversation_id=conversation_id, owner_id=current_user.id
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation
