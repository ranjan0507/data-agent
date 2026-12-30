import asyncio


import pytest

from backend.app import storage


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
