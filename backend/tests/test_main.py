from sqlalchemy.exc import SQLAlchemyError

from backend.app.db import database


def test_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.json() == {
        "message": "Backend is running"
    }


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "database": "connected"
    }


def test_health_reports_database_failure(client, monkeypatch):
    def fail_connection():
        raise SQLAlchemyError("Database unavailable")

    monkeypatch.setattr(database.engine, "connect", fail_connection)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "detail": {"status": "unhealthy", "database": "disconnected"}
    }
