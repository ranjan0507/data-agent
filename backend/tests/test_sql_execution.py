import pytest

from backend.app import storage
from backend.app.analytics import engine
from backend.app.analytics.engine import (
    MAX_RESULT_ROWS,
    SQLExecutionError,
    SQLQueryTimeoutError,
    execute_sql,
    run_sql,
)


def test_average_uses_all_dataset_rows(write_dataset):
    ages = list(range(1, 1502))
    dataset = write_dataset(
        "age\n" + "\n".join(map(str, ages)) + "\n",
    )

    result = run_sql(
        dataset,
        'SELECT AVG("age") AS average_age FROM _dataset',
    )

    assert result["rows"] == [[751.0]]
    assert result["returned_row_count"] == 1
    assert result["truncated"] is False


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 1; SELECT 2",
        "DROP TABLE _dataset",
        "SELECT * FROM another_dataset",
        "SELECT * FROM read_csv('C:/private.csv')",
        "SELECT query('SELECT 1')",
    ],
)
def test_rejects_unsafe_sql(write_dataset, query):
    dataset = write_dataset("age\n21\n")

    with pytest.raises(SQLExecutionError):
        run_sql(dataset, query)


def test_caps_returned_rows_and_marks_truncation(write_dataset):
    dataset = write_dataset(
        "age\n" + "\n".join(str(age) for age in range(MAX_RESULT_ROWS + 1)),
    )

    result = run_sql(dataset, "SELECT age FROM _dataset")

    assert result["returned_row_count"] == MAX_RESULT_ROWS
    assert len(result["rows"]) == MAX_RESULT_ROWS
    assert result["truncated"] is True


def test_sql_preserves_long_values_within_response_limit(write_dataset):
    text = "x" * 250
    dataset = write_dataset(f"label\n{text}\n")
    result = run_sql(dataset, "SELECT label FROM _dataset")
    assert result["rows"] == [[text]]
    assert result["truncated"] is False


def test_sql_truncates_on_byte_limit(write_dataset, monkeypatch):
    monkeypatch.setattr("backend.app.analytics.engine.MAX_RESPONSE_BYTES", 250)
    dataset = write_dataset("label\nshort\n" + "x" * 250 + "\n")
    result = run_sql(dataset, "SELECT label FROM _dataset ORDER BY label")
    assert result["rows"] == [["short"]]
    assert result["truncated"] is True


def test_execute_sql_returns_complete_results(write_dataset):
    total_rows = 2500

    dataset = write_dataset(
        "value\n"
        + "\n".join(str(i) for i in range(total_rows))
        + "\n"
    )

    query = "SELECT value FROM _dataset ORDER BY value"

    with execute_sql(dataset, query) as (columns, column_types, rows):
        assert columns == ["value"]
        assert column_types == ["BIGINT"]

        result = list(rows)

    assert len(result) == total_rows
    assert result[0] == [0]
    assert result[-1] == [2499]


#### Test 2 — Batch size does not affect correctness

def test_execute_sql_fetches_multiple_batches(
    write_dataset,
    monkeypatch,
):
    monkeypatch.setattr(engine, "FETCH_BATCH_SIZE", 3)

    dataset = write_dataset(
        "value\n1\n2\n3\n4\n5\n6\n7\n8\n"
    )

    with execute_sql(
        dataset,
        "SELECT value FROM _dataset ORDER BY value",
    ) as (_, _, rows):
        result = list(rows)

    assert result == [
        [1],
        [2],
        [3],
        [4],
        [5],
        [6],
        [7],
        [8],
    ]


#### Test 3 — Complete SQL result persistence


def test_complete_sql_result_can_be_persisted(write_dataset):
    total_rows = 5000

    dataset = write_dataset(
        "value\n"
        + "\n".join(str(i) for i in range(total_rows))
        + "\n"
    )

    query = "SELECT value FROM _dataset ORDER BY value"

    with execute_sql(dataset, query) as (columns, column_types, rows):
        storage_key, row_count = storage.save_result(rows)

    assert columns == ["value"]
    assert column_types == ["BIGINT"]
    assert row_count == total_rows

    saved_rows = list(storage.read_result(storage_key))

    assert len(saved_rows) == total_rows
    assert saved_rows[0] == [0]
    assert saved_rows[-1] == [4999]


#### Test 4 — Empty results preserve schema

def test_execute_sql_empty_result_preserves_schema(write_dataset):
    dataset = write_dataset(
        "value\n10\n20\n30\n"
    )

    query = "SELECT value FROM _dataset WHERE value > 100"

    with execute_sql(dataset, query) as (columns, column_types, rows):
        assert columns == ["value"]
        assert column_types == ["BIGINT"]
        assert list(rows) == []

#### Test 5 — Complete results ignore preview byte limits

def test_complete_results_ignore_preview_byte_limit(
    write_dataset,
    monkeypatch,
):
    monkeypatch.setattr(engine, "MAX_RESPONSE_BYTES", 250)

    text = "x" * 500

    dataset = write_dataset(
        f"label\n{text}\n"
    )

    with execute_sql(
        dataset,
        "SELECT label FROM _dataset",
    ) as (_, _, rows):
        storage_key, row_count = storage.save_result(rows)

    assert row_count == 1
    assert list(storage.read_result(storage_key)) == [[text]]


#### Test 6 — JSON-compatible row conversion

def test_execute_sql_converts_values_for_storage(write_dataset):
    dataset = write_dataset(
        "id,date,active,score\n"
        "1,2025-01-01,true,10.5\n"
        "2,2025-01-02,false,\n"
    )

    query = """
        SELECT id, date, active, score
        FROM _dataset
        ORDER BY id
    """

    with execute_sql(dataset, query) as (_, _, rows):
        result = list(rows)

    assert result == [
        [1, "2025-01-01", True, 10.5],
        [2, "2025-01-02", False, None],
    ]

#### Test 7 — SQL validation is still enforced

def test_execute_sql_rejects_unsafe_queries(write_dataset):
    dataset = write_dataset(
        "value\n1\n2\n"
    )

    with pytest.raises(SQLExecutionError):
        with execute_sql(dataset, "DROP TABLE _dataset"):
            pytest.fail("Unsafe SQL must not reach the caller.")

#### Test 8 — Timeout during persistence removes incomplete files

def test_timeout_during_persistence_removes_incomplete_file(
    write_dataset,
    storage_dir,
    monkeypatch,
):
    dataset = write_dataset(
        "value\n1\n2\n3\n4\n"
    )

    monkeypatch.setattr(engine, "FETCH_BATCH_SIZE", 2)

    current_time = [100.0]

    def fake_monotonic():
        return current_time[0]

    monkeypatch.setattr(engine, "monotonic", fake_monotonic)

    with pytest.raises(SQLQueryTimeoutError):
        with execute_sql(
            dataset,
            "SELECT value FROM _dataset ORDER BY value",
        ) as (_, _, rows):

            def delayed_rows():
                for row in rows:
                    yield row
                    current_time[0] += 3

            storage.save_result(delayed_rows())

    result_directory = storage_dir / "results"

    assert result_directory.exists()
    assert list(result_directory.iterdir()) == []
