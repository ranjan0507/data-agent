import csv
from io import StringIO

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage
from backend.app.analytics import engine, results
from backend.app.db import database
from backend.app.db.models import AnalysisRecord, Conversation, Dataset, Result


def upload(client, headers, content):
    response = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("values.csv", content, "text/csv")},
    )
    assert response.status_code == 201
    dataset_id = response.json()["id"]
    response = client.post(f"/datasets/{dataset_id}/conversations", headers=headers)
    assert response.status_code == 201
    return {
        "owner_id": client.get("/auth/me", headers=headers).json()["id"],
        "dataset_id": dataset_id,
        "conversation_id": response.json()["id"],
    }


def test_upload_to_complete_download(client, session_factory):
    credentials = {"email": "analyst@example.com", "password": "test-password"}
    assert client.post("/auth/register", json=credentials).status_code == 201
    login = client.post("/auth/login", json=credentials)
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    content = "x\n" + "".join(f"{i}\n" for i in range(5000))
    scope = upload(client, headers, content)
    expected = [[i * 2] for i in range(5000)]
    key = results.execute_and_store(
        **scope, query="SELECT x * 2 AS doubled FROM _dataset ORDER BY x"
    )
    with session_factory() as db:
        result = db.get(Result, key)
        record = db.get(AnalysisRecord, result.analysis_record_id)
        assert record.status == "completed"
        assert result.row_count == len(expected)
        assert list(storage.read_result(result.storage_key)) == expected

    preview = results.get_result_preview(**scope, result_id=key)
    assert preview["rows"] == expected[:20]
    assert preview["truncated"] is True
    url = f"/conversations/{scope['conversation_id']}/results/{key}"
    default = client.get(url, headers=headers).json()
    assert default["total_pages"] == 50
    assert default["rows"] == expected[:100]
    pages = []
    for page in range(1, 6):
        response = client.get(
            url, headers=headers, params={"page": page, "page_size": 1000}
        )
        assert response.status_code == 200
        pages.extend(response.json()["rows"])
    assert pages == expected

    download = client.get(url + "/download", headers=headers)
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("text/csv")
    assert "attachment" in download.headers["content-disposition"]
    assert "no-store" in download.headers["cache-control"]
    reader = csv.reader(StringIO(download.text))
    assert next(reader) == ["doubled"]
    assert [[int(value)] for (value,) in reader] == expected


@pytest.fixture
def owned_result(client, auth_headers):
    headers = auth_headers("owner@example.com")
    scope = upload(client, headers, "x\n1\n2\n")
    key = results.execute_and_store(**scope, query="SELECT x FROM _dataset")
    return headers, scope, key


def test_result_endpoints_enforce_scope(
    client, owned_result, auth_headers, monkeypatch
):
    headers, scope, key = owned_result
    other_user = auth_headers("other@example.com")
    same_dataset = client.post(
        f"/datasets/{scope['dataset_id']}/conversations", headers=headers
    ).json()["id"]
    other_dataset = upload(client, headers, "x\n3\n")

    def forbidden_read(key):
        pytest.fail("Rejected requests must not open the result file")

    monkeypatch.setattr(storage, "read_result", forbidden_read)
    for suffix in ("", "/download"):
        url = f"/conversations/{scope['conversation_id']}/results/{key}{suffix}"
        assert client.get(url).status_code == 401
        assert client.get(url, headers=other_user).status_code == 404
        for conversation in (same_dataset, other_dataset["conversation_id"]):
            wrong = f"/conversations/{conversation}/results/{key}{suffix}"
            assert client.get(wrong, headers=headers).status_code == 404


def test_invalid_page_parameters(client, owned_result):
    headers, scope, key = owned_result
    url = f"/conversations/{scope['conversation_id']}/results/{key}"
    for params in ({"page": 0}, {"page_size": 0}, {"page_size": 1001}):
        assert client.get(url, headers=headers, params=params).status_code == 422


def test_result_file_errors_before_streaming(client, owned_result, storage_dir):
    headers, scope, key = owned_result
    url = f"/conversations/{scope['conversation_id']}/results/{key}"
    (path,) = (storage_dir / "results").iterdir()
    path.write_text("invalid", encoding="utf-8")
    for endpoint in (url, url + "/download"):
        response = client.get(endpoint, headers=headers)
        assert response.status_code == 500
        assert response.json() == {"detail": "Could not read result."}
    path.unlink()
    for endpoint in (url, url + "/download"):
        assert client.get(endpoint, headers=headers).status_code == 404


def test_timeout_rolls_back_partial_result(
    client, auth_headers, session_factory, storage_dir, monkeypatch
):
    scope = upload(client, auth_headers("timeout@example.com"), "x\n1\n2\n")
    monkeypatch.setattr(engine, "FETCH_BATCH_SIZE", 1)
    # Start, SQL setup, first batch, then expire before the second batch.
    times = iter([0, 0, 0, 0])
    monkeypatch.setattr(
        engine, "monotonic", lambda: next(times, engine.QUERY_TIMEOUT_SECONDS + 1)
    )
    with pytest.raises(engine.SQLQueryTimeoutError):
        results.execute_and_store(**scope, query="SELECT x FROM _dataset")
    with session_factory() as db:
        assert db.scalars(select(AnalysisRecord)).one().status == "failed"
        assert db.scalar(select(Result)) is None
    assert not list(storage_dir.rglob("*.jsonl"))


@pytest.fixture
def deletion_context(owned_result):
    # The isolated SQLite fixture shares a single connection across requests.
    with database.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    return owned_result


def test_dataset_deletion_cleans_up_results(
    client, deletion_context, session_factory, storage_dir
):
    headers, scope, key = deletion_context
    second = results.execute_and_store(**scope, function_name="descriptive_statistics")
    other = upload(client, headers, "x\n4\n")
    other_key = results.execute_and_store(**other, query="SELECT x FROM _dataset")
    with session_factory() as db:
        result = db.get(Result, key)
        analysis_id = result.analysis_record_id
        path = storage_dir / "results" / result.storage_key
        assert path.is_file()
    response = client.delete(f"/datasets/{scope['dataset_id']}", headers=headers)
    assert response.status_code == 204
    with session_factory() as db:
        assert db.get(Dataset, scope["dataset_id"]) is None
        assert db.get(Conversation, scope["conversation_id"]) is None
        assert db.get(AnalysisRecord, analysis_id) is None
        assert db.get(Result, key) is None
        assert db.get(Result, second) is None
        other_file = db.get(Result, other_key).storage_key
        other_csv = db.get(Dataset, other["dataset_id"]).stored_filename
    assert list(storage_dir.glob("*.csv")) == [storage_dir / other_csv]
    assert list(storage_dir.rglob("*.jsonl")) == [storage_dir / "results" / other_file]
    assert list(storage.read_result(other_file)) == [[4]]
    assert not path.exists()


def test_delete_rollback_preserves_files(
    client, deletion_context, session_factory, storage_dir, monkeypatch
):
    headers, scope, key = deletion_context
    before = {p: p.read_bytes() for p in storage_dir.rglob("*") if p.is_file()}

    def fail_commit(db):
        db.flush()
        raise SQLAlchemyError("Commit failed")

    monkeypatch.setattr(session_factory.class_, "commit", fail_commit)
    response = client.delete(f"/datasets/{scope['dataset_id']}", headers=headers)
    assert response.status_code == 500
    assert response.json()["detail"] == "Could not delete dataset metadata."
    with session_factory() as db:
        assert db.get(Dataset, scope["dataset_id"]) is not None
        assert db.get(Result, key) is not None
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("failure", ["csv", "result"])
def test_delete_continues_after_cleanup_error(
    client, deletion_context, session_factory, storage_dir, monkeypatch, failure
):
    headers, scope, key = deletion_context
    results.execute_and_store(**scope, query="SELECT COUNT(*) FROM _dataset")
    delete_result = storage.delete_result
    failed = []

    def fail_once(filename):
        if not failed:
            failed.append(filename)
            raise OSError("File unavailable")
        delete_result(filename)

    monkeypatch.setattr(storage, f"delete_{failure}", fail_once)
    response = client.delete(f"/datasets/{scope['dataset_id']}", headers=headers)
    assert response.status_code == 500
    assert "metadata was deleted" in response.json()["detail"]
    with session_factory() as db:
        assert db.get(Dataset, scope["dataset_id"]) is None
        assert db.get(Result, key) is None
    assert [p.name for p in storage_dir.rglob("*") if p.is_file()] == failed
    assert len(failed) == 1
