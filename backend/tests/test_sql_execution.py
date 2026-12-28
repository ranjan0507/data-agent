import pytest

from backend.app.analytics.engine import (
    MAX_RESULT_ROWS,
    SQLExecutionError,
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
