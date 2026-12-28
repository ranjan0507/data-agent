import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Settings and the default engine are created at import time. Keep them offline.
os.environ.update(
    DATABASE_URL="sqlite://",
    DATABASE_URL_POOLED="sqlite://",
    JWT_SECRET_KEY="test-only-signing-key-for-backend-tests",
    JWT_ALGORITHM="HS256",
    ACCESS_TOKEN_EXPIRE_MINUTES="60",
)

from backend.app.api.routes import health
from backend.app.core.config import settings
from backend.app.core.security import create_access_token
from backend.app.db import database
from backend.app.db.models import Dataset, User
from backend.app.main import app


@pytest.fixture(autouse=True)
def storage_dir(tmp_path, monkeypatch):
    directory = tmp_path / "storage"
    directory.mkdir()
    monkeypatch.setattr(settings, "storage_dir", str(directory))
    return directory


@pytest.fixture
def session_factory(monkeypatch):
    # StaticPool shares one in-memory database with FastAPI's worker threads.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    sessions = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(database, "engine", engine)
    # The health route imports the engine directly and bypasses get_db.
    monkeypatch.setattr(health, "engine", engine)
    try:
        database.Base.metadata.create_all(engine)
        yield sessions
    finally:
        engine.dispose()


@pytest.fixture
def client(session_factory):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth_headers(session_factory):
    def create_headers(email: str) -> dict[str, str]:
        with session_factory() as db:
            user = User(email=email, hashed_password="unused-in-this-test", is_active=True)
            db.add(user)
            db.commit()
            token = create_access_token(user.id)
        return {"Authorization": f"Bearer {token}"}

    return create_headers


@pytest.fixture
def write_dataset(storage_dir):
    def write(content: str) -> Dataset:
        path = storage_dir / f"{uuid4().hex}.csv"
        path.write_text(content, encoding="utf-8")
        return Dataset(
            id=1,
            owner_id=1,
            original_filename="data.csv",
            stored_filename=path.name,
            file_size=path.stat().st_size,
            content_type="text/csv",
        )

    return write
