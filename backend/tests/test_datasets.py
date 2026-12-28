import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage


def test_upload_list_and_get_dataset(client, auth_headers, storage_dir):
    headers = auth_headers("owner@example.com")
    csv_content = b"month,total\nJan,12\n"

    response = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("sales.csv", csv_content, "text/csv")},
    )

    assert response.status_code == 201
    dataset = response.json()
    assert dataset["original_filename"] == "sales.csv"
    assert dataset["file_size"] == len(csv_content)

    saved_files = list(storage_dir.glob("*.csv"))
    assert len(saved_files) == 1

    listed = client.get("/datasets", headers=headers)
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == dataset["id"]

    retrieved = client.get(f"/datasets/{dataset['id']}", headers=headers)
    assert retrieved.status_code == 200
    assert retrieved.json()["id"] == dataset["id"]


def test_upload_requires_authentication(client):

    response = client.post(
        "/datasets",
        files={"file": ("sales.csv", b"month,total\nJan,12\n", "text/csv")},
    )

    assert response.status_code == 401


def test_upload_rejects_invalid_files(client, auth_headers, storage_dir):
    headers = auth_headers("uploader@example.com")

    wrong_extension = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("sales.txt", b"not csv", "text/plain")},
    )
    assert wrong_extension.status_code == 400

    malformed_csv = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("sales.csv", b"a,b\n1\n", "text/csv")},
    )
    assert malformed_csv.status_code == 400
    assert not list(storage_dir.iterdir())


def test_upload_rejects_files_over_limit(
    client, auth_headers, storage_dir, monkeypatch
):
    headers = auth_headers("large-upload@example.com")
    monkeypatch.setattr(storage, "MAX_UPLOAD_SIZE", 5)

    response = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("sales.csv", b"a,b\n1,12\n", "text/csv")},
    )

    assert response.status_code == 413
    assert list(storage_dir.glob("*.csv")) == []
    assert list(storage_dir.glob("*.tmp")) == []


def test_dataset_is_private_and_delete_removes_file(client, auth_headers, storage_dir):
    owner_headers = auth_headers("owner2@example.com")
    other_headers = auth_headers("other@example.com")

    upload = client.post(
        "/datasets",
        headers=owner_headers,
        files={"file": ("sales.csv", b"month,total\nJan,12\n", "text/csv")},
    )
    assert upload.status_code == 201

    dataset_id = upload.json()["id"]
    saved_file = next(storage_dir.glob("*.csv"))

    assert (
        client.get(f"/datasets/{dataset_id}", headers=other_headers).status_code == 404
    )
    assert (
        client.delete(f"/datasets/{dataset_id}", headers=other_headers).status_code
        == 404
    )
    assert saved_file.exists()

    deleted = client.delete(f"/datasets/{dataset_id}", headers=owner_headers)
    assert deleted.status_code == 204
    assert not saved_file.exists()
    assert (
        client.get(f"/datasets/{dataset_id}", headers=owner_headers).status_code == 404
    )


def test_storage_rejects_paths_outside_dataset_directory(storage_dir):
    outside = storage_dir.parent / ("a" * 32 + ".csv")
    outside.write_bytes(b"value\n1\n")
    filename = "../" + outside.name
    with pytest.raises(storage.DatasetFileError):
        storage.get_dataset_path(filename)
    with pytest.raises(ValueError):
        storage.delete_csv(filename)
    assert outside.exists()


def test_uploaded_file_uses_managed_storage_name(client, auth_headers, storage_dir):
    content = b"month,total\nJan,12\n"
    response = client.post(
        "/datasets",
        headers=auth_headers("storage@example.com"),
        files={"file": ("sales.csv", content, "text/csv")},
    )
    assert response.status_code == 201
    (saved,) = storage_dir.iterdir()
    assert saved.name != "sales.csv"
    assert storage.get_dataset_path(saved.name).read_bytes() == content


def test_failed_metadata_commit_removes_csv(
    client, auth_headers, storage_dir, session_factory, monkeypatch
):
    headers = auth_headers("rollback@example.com")

    def fail_commit(self):
        raise SQLAlchemyError("Commit failed")

    monkeypatch.setattr(session_factory.class_, "commit", fail_commit)
    response = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("data.csv", b"score\n1\n", "text/csv")},
    )
    assert response.status_code == 500
    assert response.json()["detail"] == "Could not save dataset metadata."
    assert not list(storage_dir.iterdir())
    assert client.get("/datasets", headers=headers).json() == []


def test_delete_reports_file_cleanup_failure(client, auth_headers, monkeypatch):
    headers = auth_headers("cleanup@example.com")
    upload = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("data.csv", b"score\n1\n", "text/csv")},
    )
    url = f"/datasets/{upload.json()['id']}"

    def fail_delete(filename):
        raise OSError("File unavailable")

    monkeypatch.setattr(storage, "delete_csv", fail_delete)
    response = client.delete(url, headers=headers)
    assert response.status_code == 500
    assert (
        response.json()["detail"]
        == "Dataset metadata was deleted, but its file could not be removed."
    )
    assert client.get(url, headers=headers).status_code == 404


def test_refresh_failure_keeps_committed_csv(
    client, auth_headers, storage_dir, session_factory, monkeypatch
):
    headers = auth_headers("refresh@example.com")

    def fail_refresh(self, dataset):
        raise SQLAlchemyError("Refresh failed")

    monkeypatch.setattr(session_factory.class_, "refresh", fail_refresh)
    response = client.post(
        "/datasets",
        headers=headers,
        files={"file": ("data.csv", b"score\n1\n", "text/csv")},
    )
    assert response.status_code == 500
    assert len(client.get("/datasets", headers=headers).json()) == 1
    (saved,) = storage_dir.iterdir()
    assert saved.read_bytes() == b"score\n1\n"
