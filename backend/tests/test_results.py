import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage
from backend.app.analytics.engine import SQLExecutionError
from backend.app.analytics.functions import AnalysisFunctionError
from backend.app.analytics.results import execute_and_store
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
