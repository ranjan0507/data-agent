from pathlib import Path

import pytest

from backend.app.analytics.analysis_common import AnalysisFunctionError
from backend.app.analytics.functions import run_analysis_function
from backend.app.core.config import settings
from backend.app.db.models import Dataset


def make_dataset(path: Path) -> Dataset:
    return Dataset(
        id=1,
        owner_id=1,
        original_filename="data.csv",
        stored_filename=path.name,
        file_size=path.stat().st_size,
        content_type="text/csv",
    )


def write_dataset(tmp_path: Path, content: str, monkeypatch) -> Dataset:
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))
    path = tmp_path / f"{'a' * 32}.csv"
    path.write_text(content, encoding="utf-8")
    return make_dataset(path)


def test_descriptive_statistics_returns_numeric_and_categorical_summaries(
    tmp_path, monkeypatch
):
    dataset = write_dataset(
        tmp_path,
        "score,group\n10,a\n20,b\n30,a\n",
        monkeypatch,
    )

    response = run_analysis_function(
        dataset,
        "descriptive_statistics",
        {},
    )

    assert response["function"] == "descriptive_statistics"
    assert response["result"]["columns"]["score"] == {
        "type": "numeric",
        "count": 3,
        "missing_count": 0,
        "min": 10,
        "max": 30,
        "mean": 20.0,
        "median": 20.0,
        "std_dev": 10.0,
    }
    assert response["result"]["columns"]["group"] == {
        "type": "categorical",
        "distinct_count": 2,
        "missing_count": 0,
        "top_values": [
            {"value": "a", "count": 2},
            {"value": "b", "count": 1},
        ],
    }


def test_correlation_uses_pairwise_non_null_rows(tmp_path, monkeypatch):
    dataset = write_dataset(
        tmp_path,
        "x,y,constant\n1,2,7\n2,4,7\n3,6,7\n4,,7\n",
        monkeypatch,
    )

    response = run_analysis_function(
        dataset,
        "correlation",
        {"columns": ["x", "y", "constant"]},
    )

    matrix = response["result"]["matrix"]
    assert response["result"]["method"] == "pearson"
    assert matrix["x"]["y"] == pytest.approx(1.0)
    assert matrix["x"]["constant"] is None


def test_outlier_detection_uses_iqr_and_caps_distinct_outlier_values(
    tmp_path, monkeypatch
):
    values = list(range(1, 21)) + [100, 101, 102]
    dataset = write_dataset(
        tmp_path,
        "value\n" + "\n".join(map(str, values)) + "\n",
        monkeypatch,
    )

    response = run_analysis_function(
        dataset,
        "outlier_detection",
        {"limit": 2},
    )

    result = response["result"]["columns"]["value"]
    assert response["result"]["method"] == "iqr"
    assert result["outlier_count"] == 3
    assert result["outliers"] == [
        {"value": 100, "count": 1},
        {"value": 101, "count": 1},
    ]
    assert result["truncated"] is True


def test_analysis_returns_structured_error_for_invalid_parameters(
    tmp_path, monkeypatch
):
    dataset = write_dataset(tmp_path, "score\n10\n20\n", monkeypatch)

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(
            dataset,
            "descriptive_statistics",
            {"top_values_limit": 0},
        )

    assert error.value.code == "invalid_arguments"
    assert error.value.as_dict()["error"]["details"][0]["field"] == (
        "top_values_limit"
    )


def test_analysis_rejects_unknown_columns(tmp_path, monkeypatch):
    dataset = write_dataset(tmp_path, "score\n10\n20\n", monkeypatch)

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(
            dataset,
            "correlation",
            {"columns": ["missing", "score"]},
        )

    assert error.value.code == "invalid_columns"


def test_correlation_requires_two_numeric_columns(tmp_path, monkeypatch):
    dataset = write_dataset(tmp_path, "score\n10\n20\n", monkeypatch)

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(dataset, "correlation", {})

    assert error.value.code == "insufficient_columns"


def test_dispatcher_rejects_unsupported_function_including_forecast():
    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(None, "forecast", {})

    assert error.value.code == "unsupported_function"
    assert error.value.as_dict()["error"]["code"] == "unsupported_function"
