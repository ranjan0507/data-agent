from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.security import (
    create_access_token,
    hash_password,
    normalize_email,
    verify_password,
)
from backend.app.db.models import User


def register_user(db: Session, email: str, password: str) -> User | None:
    email = normalize_email(email)
    if db.scalar(select(User).where(User.email == email)) is not None:
        return None
    user = User(email=email, hashed_password=hash_password(password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def login(db: Session, email: str, password: str) -> str | None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if (
        user is None
        or not user.is_active
        or not verify_password(password, user.hashed_password)
    ):
        return None
    return create_access_token(user.id)
