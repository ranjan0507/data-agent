import asyncio
import csv
import json
from io import StringIO

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage
from backend.app.analytics import results
from backend.app.analytics.engine import SQLExecutionError
from backend.app.analytics.functions import AnalysisFunctionError
from backend.app.analytics.results import execute_and_store, get_result_preview
from backend.app.db.models import AnalysisRecord, Conversation, Dataset, Result, User


def test_save_and_read_result(storage_dir):
    rows = [
        ["Mumbai", 150000],
        ["Delhi", 120000],
        ["Bangalore", 180000],
    ]

    storage_key, row_count = storage.save_result(rows)

    assert row_count == 3
    assert storage_key.endswith(".jsonl")

    path = storage_dir / "results" / storage_key

    assert path.is_file()
    assert list(storage.read_result(storage_key)) == rows


def test_result_preserves_json_values():
    rows = [
        [1, "Alice", 15.5, True, None],
        [2, "Bob", 20.75, False, None],
        [3, "नमस्ते", 0, True, "line one\nline two"],
        [4, {"mean": 25.5}, [1, 2, 3], False, None],
    ]

    storage_key, row_count = storage.save_result(rows)

    assert row_count == 4
    assert list(storage.read_result(storage_key)) == rows


def test_save_empty_result(storage_dir):
    storage_key, row_count = storage.save_result([])

    assert row_count == 0
    assert (storage_dir / "results" / storage_key).is_file()
    assert list(storage.read_result(storage_key)) == []


def test_save_result_accepts_generator():
    rows = ([number, number * 2] for number in range(5000))

    storage_key, row_count = storage.save_result(rows)

    assert row_count == 5000

    saved_rows = storage.read_result(storage_key)

    assert next(saved_rows) == [0, 0]
    assert next(saved_rows) == [1, 2]

    saved_rows.close()


def test_result_filenames_are_unique():
    first_key, _ = storage.save_result([[1]])
    second_key, _ = storage.save_result([[1]])

    assert first_key != second_key


def test_delete_result(storage_dir):
    storage_key, _ = storage.save_result([[1], [2]])

    path = storage_dir / "results" / storage_key

    assert path.exists()

    storage.delete_result(storage_key)

    assert not path.exists()

    storage.delete_result(storage_key)


def test_read_missing_result():
    storage_key = "a" * 32 + ".jsonl"

    with pytest.raises(FileNotFoundError):
        list(storage.read_result(storage_key))


@pytest.mark.parametrize(
    "storage_key",
    [
        "../private.jsonl",
        "../../secret.jsonl",
        "invalid.jsonl",
        "a" * 32 + ".csv",
        "a" * 32 + ".jsonl/other",
        r"C:\private\result.jsonl",
    ],
)
def test_rejects_invalid_result_storage_keys(storage_key):
    with pytest.raises(ValueError):
        list(storage.read_result(storage_key))

    with pytest.raises(ValueError):
        storage.delete_result(storage_key)


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_failed_write_removes_incomplete_file(storage_dir, error):
    def failing_rows():
        yield [1, "Alice"]
        yield [2, "Bob"]
        raise error("Execution failed")

    with pytest.raises(error, match="Execution failed"):
        storage.save_result(failing_rows())

    result_dir = storage_dir / "results"

    assert list(result_dir.iterdir()) == []


def test_rejects_non_finite_numbers(storage_dir):
    rows = [
        [1, 10],
        [2, float("nan")],
    ]

    with pytest.raises(ValueError):
        storage.save_result(rows)

    assert list((storage_dir / "results").iterdir()) == []


def test_rejects_invalid_row_format(storage_dir):
    with pytest.raises(ValueError, match="Each result row"):
        storage.save_result(["invalid row"])

    assert list((storage_dir / "results").iterdir()) == []


def test_rejects_corrupt_result_row(storage_dir):
    storage_key, _ = storage.save_result([[1]])

    path = storage_dir / "results" / storage_key

    path.write_text('{"invalid":true}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid result row"):
        list(storage.read_result(storage_key))


@pytest.fixture
def scope(session_factory, write_dataset):
    with session_factory.begin() as db:
        user = User(email="owner@example.com", hashed_password="unused")
        db.add(user)
        db.flush()
        dataset = write_dataset("x\n10\n20\n30\n")
        dataset.owner_id = user.id
        db.add(dataset)
        db.flush()
        conversation = Conversation(dataset_id=dataset.id)
        db.add(conversation)
        db.flush()
        return dict(
            owner_id=user.id, dataset_id=dataset.id, conversation_id=conversation.id
        )


def test_sql_persistence(scope, session_factory):
    query = "SELECT a.x FROM _dataset a " + " ".join(
        f"CROSS JOIN _dataset {alias}" for alias in "bcdefg"
    )
    full = execute_and_store(**scope, query=query)
    empty = execute_and_store(**scope, query=query + " WHERE FALSE")
    assert full != empty
    with session_factory() as db:
        for key, count in [(full, 2187), (empty, 0)]:
            result = db.get(Result, key)
            record = db.get(AnalysisRecord, result.analysis_record_id)
            assert record.status == "completed"
            assert record.created_at is not None
            assert record.operation_type == "sql"
            assert record.operation_details == {
                "query": query if count else query + " WHERE FALSE"
            }
            assert record.dataset_id == result.dataset_id == scope["dataset_id"]
            assert (
                record.conversation_id
                == result.conversation_id
                == scope["conversation_id"]
            )
            assert result.columns == [{"name": "x", "type": "BIGINT"}]
            assert result.row_count == count
            assert sum(1 for row in storage.read_result(result.storage_key)) == count


def test_function_persistence(scope, session_factory):
    operation = dict(
        function_name="descriptive_statistics", parameters={"columns": ["x"]}
    )
    key = execute_and_store(**scope, **operation)
    with session_factory() as db:
        result = db.get(Result, key)
        record = db.get(AnalysisRecord, result.analysis_record_id)
        assert record.status == "completed"
        assert record.operation_type == "function"
        assert record.operation_details == operation
        assert result.row_count == 1
        assert result.columns == [{"name": "result", "type": "JSON"}]
        [row] = storage.read_result(result.storage_key)
        assert row[0]["columns"]["x"]["mean"] == 20


@pytest.mark.parametrize(
    "operation,error",
    [
        ({"query": "DROP TABLE _dataset"}, SQLExecutionError),
        ({"function_name": "unsupported"}, AnalysisFunctionError),
    ],
)
def test_rejected_analysis(scope, session_factory, storage_dir, operation, error):
    with pytest.raises(error):
        execute_and_store(**scope, **operation)
    with session_factory() as db:
        assert db.scalars(select(AnalysisRecord)).one().status == "failed"
        assert db.scalar(select(Result)) is None
    assert not list(storage_dir.rglob("*.jsonl"))


def test_scope_checked_before_execution(scope, session_factory, storage_dir):
    with session_factory.begin() as db:
        other = User(email="other@example.com", hashed_password="unused")
        dataset = Dataset(
            owner_id=scope["owner_id"],
            original_filename="other.csv",
            stored_filename="b" * 32 + ".csv",
            file_size=8,
            content_type="text/csv",
        )
        db.add_all([other, dataset])
        db.flush()
        conversation = Conversation(dataset_id=dataset.id)
        db.add(conversation)
        db.flush()
        invalid = [
            dict(scope, owner_id=other.id),
            dict(scope, conversation_id=conversation.id),
        ]
    for context in invalid:
        with pytest.raises(PermissionError):
            execute_and_store(**context, query="SELECT * FROM _dataset")
    with session_factory() as db:
        assert db.scalar(select(AnalysisRecord)) is None
        assert db.scalar(select(Result)) is None
    assert not list(storage_dir.rglob("*.jsonl"))


@pytest.mark.parametrize(
    "operation",
    [
        {},
        dict(query="SELECT 1", function_name="correlation"),
        dict(query="SELECT 1", parameters={}),
    ],
)
def test_invalid_operation(scope, operation):
    with pytest.raises(ValueError):
        execute_and_store(**scope, **operation)


def test_storage_failure_records_error(scope, session_factory, monkeypatch):
    def fail(rows):
        raise OSError("Storage unavailable")

    monkeypatch.setattr(storage, "save_result", fail)
    with pytest.raises(OSError, match="Storage unavailable"):
        execute_and_store(**scope, query="SELECT * FROM _dataset")
    with session_factory() as db:
        assert db.scalars(select(AnalysisRecord)).one().status == "failed"
        assert db.scalar(select(Result)) is None


@pytest.mark.parametrize("committed", [False, True])
def test_commit_failure_preserves_consistency(
    scope, session_factory, storage_dir, monkeypatch, committed
):
    original_commit = session_factory.class_.commit
    calls = 0

    def commit(db):
        nonlocal calls
        calls += 1
        if calls == 2:
            if committed:
                original_commit(db)
            raise SQLAlchemyError("Commit interrupted")
        return original_commit(db)

    monkeypatch.setattr(session_factory.class_, "commit", commit)
    with pytest.raises(SQLAlchemyError, match="Commit interrupted"):
        execute_and_store(**scope, query="SELECT COUNT(*) FROM _dataset")
    with session_factory() as db:
        record = db.scalars(select(AnalysisRecord)).one()
        result = db.scalar(select(Result))
        if committed:
            assert record.status == "completed"
            assert list(storage.read_result(result.storage_key)) == [[3]]
        else:
            assert record.status == "failed"
            assert result is None
            assert not list(storage_dir.rglob("*.jsonl"))


@pytest.fixture
def sql_result(scope):
    return execute_and_store(**scope, query="SELECT x FROM _dataset ORDER BY x")


def test_preview_limit_and_schema(scope, sql_result):
    preview = get_result_preview(**scope, result_id=sql_result, limit=2)
    assert preview == dict(
        result_id=sql_result,
        columns=[{"name": "x", "type": "BIGINT"}],
        row_count=3,
        returned_row_count=2,
        truncated=True,
        rows=[[10], [20]],
    )
    complete = get_result_preview(**scope, result_id=sql_result, limit=3)
    assert complete["rows"] == [[10], [20], [30]]
    assert complete["truncated"] is False


def test_default_preview_limit(scope):
    key = execute_and_store(
        **scope,
        query="SELECT a.x FROM _dataset a CROSS JOIN _dataset b CROSS JOIN _dataset c",
    )
    preview = get_result_preview(**scope, result_id=key)
    assert preview["row_count"] == 27
    assert preview["returned_row_count"] == len(preview["rows"]) == 20
    assert preview["truncated"] is True


def test_empty_preview(scope):
    key = execute_and_store(**scope, query="SELECT x FROM _dataset WHERE FALSE")
    preview = get_result_preview(**scope, result_id=key)
    assert preview["columns"] == [{"name": "x", "type": "BIGINT"}]
    assert preview["row_count"] == preview["returned_row_count"] == 0
    assert preview["rows"] == []
    assert preview["truncated"] is False


def test_function_preview(scope):
    key = execute_and_store(**scope, function_name="descriptive_statistics")
    preview = get_result_preview(**scope, result_id=key)
    assert preview["rows"][0][0]["columns"]["x"]["mean"] == 20
    assert preview["truncated"] is False


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5])
def test_invalid_preview_limit(scope, sql_result, limit):
    with pytest.raises(ValueError, match="Preview limit"):
        get_result_preview(**scope, result_id=sql_result, limit=limit)


@pytest.mark.parametrize(
    "field", ["owner_id", "dataset_id", "conversation_id", "result_id"]
)
def test_preview_checks_scope_before_storage(scope, sql_result, field, monkeypatch):
    request = dict(scope, result_id=sql_result)
    request[field] = "a" * 32 if field == "result_id" else request[field] + 1
    monkeypatch.setattr(
        storage, "read_result", lambda key: pytest.fail("Unauthorized read")
    )
    with pytest.raises(PermissionError, match="Result not found"):
        get_result_preview(**request)


def test_preview_byte_limit_includes_metadata_and_unicode(scope, monkeypatch):
    key = execute_and_store(
        **scope, query="SELECT '" + chr(233) * 50 + "' AS label FROM _dataset"
    )
    first = get_result_preview(**scope, result_id=key, limit=1)
    size = len(
        json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    monkeypatch.setattr(results, "MAX_PREVIEW_BYTES", size)
    assert get_result_preview(**scope, result_id=key) == first
    monkeypatch.setattr(results, "MAX_PREVIEW_BYTES", size - 1)
    preview = get_result_preview(**scope, result_id=key)
    assert preview["returned_row_count"] == 0
    assert preview["truncated"] is True
    monkeypatch.setattr(results, "MAX_PREVIEW_BYTES", 1)
    with pytest.raises(ValueError, match="metadata exceeds"):
        get_result_preview(**scope, result_id=key)


def test_preview_stops_at_limit_and_closes_reader(scope, sql_result, monkeypatch):
    closed = []

    def rows(key):
        try:
            yield [10]
            pytest.fail("Read past preview limit")
        finally:
            closed.append(True)

    monkeypatch.setattr(storage, "read_result", rows)
    assert get_result_preview(**scope, result_id=sql_result, limit=1)["rows"] == [[10]]
    assert closed == [True]


@pytest.mark.parametrize(
    "content", [None, "invalid", "[10]", "[10,20]", "[1]\n[2]\n[3]\n[4]"]
)
def test_preview_unavailable_or_corrupt(scope, sql_result, storage_dir, content):
    (path,) = (storage_dir / "results").iterdir()
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(FileNotFoundError if content is None else ValueError):
        get_result_preview(**scope, result_id=sql_result)


def test_owner_can_access_result(scope, sql_result, session_factory):
    with session_factory() as db:
        result = results.get_owned_result(db, **scope, result_id=sql_result)
        assert result is not None
        assert result.id == sql_result
        assert result.dataset_id == scope["dataset_id"]
        assert result.conversation_id == scope["conversation_id"]


def test_other_user_cannot_access_result(scope, sql_result, session_factory):
    with session_factory.begin() as db:
        other = User(email="other-user@example.com", hashed_password="unused")
        db.add(other)
        db.flush()
        request = dict(scope, owner_id=other.id)
        assert results.get_owned_result(db, **request, result_id=sql_result) is None


def test_result_isolated_between_conversations(scope, sql_result, session_factory):
    with session_factory.begin() as db:
        other = Conversation(dataset_id=scope["dataset_id"])
        db.add(other)
        db.flush()
        request = dict(scope, conversation_id=other.id)
        assert results.get_owned_result(db, **request, result_id=sql_result) is None


def test_result_isolated_between_datasets(scope, sql_result, session_factory):
    with session_factory.begin() as db:
        dataset = Dataset(
            owner_id=scope["owner_id"],
            original_filename="other.csv",
            stored_filename="b" * 32 + ".csv",
            file_size=100,
            content_type="text/csv",
        )
        db.add(dataset)
        db.flush()
        conversation = Conversation(dataset_id=dataset.id)
        db.add(conversation)
        db.flush()
        request = dict(scope, dataset_id=dataset.id, conversation_id=conversation.id)
        assert results.get_owned_result(db, **request, result_id=sql_result) is None


def test_nonexistent_result_returns_none(scope, session_factory):
    with session_factory() as db:
        assert results.get_owned_result(db, **scope, result_id="a" * 32) is None


def test_result_pages(scope, sql_result):
    for page, expected in [(1, [[10], [20]]), (2, [[30]]), (3, [])]:
        data = results.get_result_page(
            **scope, result_id=sql_result, page=page, page_size=2
        )
        assert data["rows"] == expected
        assert data["row_count"] == 3
        assert data["total_pages"] == 2
        assert data["page"] == page


def test_empty_result_page(scope):
    key = execute_and_store(**scope, query="SELECT x FROM _dataset WHERE FALSE")
    data = results.get_result_page(**scope, result_id=key)
    assert data["page_size"] == 100
    assert data["total_pages"] == 0
    assert data["rows"] == []
    assert data["columns"] == [{"name": "x", "type": "BIGINT"}]


@pytest.mark.parametrize(
    "page,size", [(0, 10), (True, 10), (1, 0), (1, 1001), (1, 2.5)]
)
def test_invalid_page(scope, sql_result, page, size):
    with pytest.raises(ValueError):
        results.get_result_page(
            **scope, result_id=sql_result, page=page, page_size=size
        )


def test_page_requires_ownership(scope, sql_result, monkeypatch):
    def forbidden_read(key):
        pytest.fail("Unauthorized file access")

    monkeypatch.setattr(storage, "read_result", forbidden_read)
    other = dict(scope, owner_id=scope["owner_id"] + 1)
    with pytest.raises(PermissionError):
        results.get_result_page(**other, result_id=sql_result)


def test_page_detects_missing_rows(scope, sql_result, storage_dir):
    (path,) = (storage_dir / "results").iterdir()
    path.write_text("[10]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="metadata"):
        results.get_result_page(**scope, result_id=sql_result)


def test_page_at_maximum_size(scope):
    query = "SELECT a.x FROM _dataset a " + " ".join(
        f"CROSS JOIN _dataset {alias}" for alias in "bcdefg"
    )
    key = execute_and_store(**scope, query=query)
    first = results.get_result_page(**scope, result_id=key, page_size=1000)
    last = results.get_result_page(**scope, result_id=key, page=3, page_size=1000)
    assert first["total_pages"] == 3
    assert len(first["rows"]) == 1000
    assert len(last["rows"]) == 187


def test_csv_complete(scope):
    query = "SELECT a.x FROM _dataset a " + " ".join(
        f"CROSS JOIN _dataset {alias}" for alias in "bcdefghi"
    )
    key = execute_and_store(**scope, query=query)
    chunks = list(results.iter_result_csv(**scope, result_id=key))
    assert len(chunks) > 1
    rows = list(csv.reader(StringIO("".join(chunks))))
    assert rows[0] == ["x"]
    assert len(rows) == 3**9 + 1


def test_csv_empty(scope):
    key = execute_and_store(**scope, query="SELECT x FROM _dataset WHERE FALSE")
    assert "".join(results.iter_result_csv(**scope, result_id=key)) == "x\r\n"


def test_csv_quoting(scope):
    query = """SELECT 'a,"b"
c' AS label, NULL AS missing FROM _dataset LIMIT 1"""
    key = execute_and_store(**scope, query=query)
    text = "".join(results.iter_result_csv(**scope, result_id=key))
    assert list(csv.reader(StringIO(text))) == [
        ["label", "missing"], ['a,"b"\nc', ""]
    ]


def test_csv_statistics(scope):
    key = execute_and_store(**scope, function_name="descriptive_statistics")
    text = "".join(results.iter_result_csv(**scope, result_id=key))
    header, row = csv.reader(StringIO(text))
    assert header == ["result"]
    assert json.loads(row[0])["columns"]["x"]["mean"] == 20


def test_csv_requires_ownership(scope, sql_result):
    other = dict(scope, owner_id=scope["owner_id"] + 1)
    with pytest.raises(PermissionError):
        next(results.iter_result_csv(**other, result_id=sql_result))


@pytest.mark.parametrize("content", ["[10]", "[10,20]", "[10]\n[20]\n[30]\n[40]"])
def test_csv_rejects_inconsistent_rows(scope, sql_result, storage_dir, content):
    (path,) = (storage_dir / "results").iterdir()
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Stored result"):
        list(results.iter_result_csv(**scope, result_id=sql_result))
