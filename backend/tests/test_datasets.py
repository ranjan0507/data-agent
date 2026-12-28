from backend.app.services import storage_services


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


def test_upload_rejects_invalid_files(client, auth_headers):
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


def test_upload_rejects_files_over_limit(client, auth_headers, storage_dir, monkeypatch):
    headers = auth_headers("large-upload@example.com")
    monkeypatch.setattr(storage_services, "MAX_UPLOAD_SIZE", 5)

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

    assert client.get(
        f"/datasets/{dataset_id}", headers=other_headers
    ).status_code == 404
    assert client.delete(
        f"/datasets/{dataset_id}", headers=other_headers
    ).status_code == 404
    assert saved_file.exists()

    deleted = client.delete(f"/datasets/{dataset_id}", headers=owner_headers)
    assert deleted.status_code == 204
    assert not saved_file.exists()
    assert client.get(
        f"/datasets/{dataset_id}", headers=owner_headers
    ).status_code == 404
