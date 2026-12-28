import pytest

from backend.app.analytics.functions import AnalysisFunctionError, run_analysis_function


def test_descriptive_statistics_returns_numeric_and_categorical_summaries(
    write_dataset,
):
    dataset = write_dataset(
        "score,group\n10,a\n20,b\n30,a\n",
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


def test_correlation_uses_pairwise_non_null_rows(write_dataset):
    dataset = write_dataset(
        "x,y,constant\n1,2,7\n2,4,7\n3,6,7\n4,,7\n",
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


def test_outlier_detection_uses_iqr_and_caps_distinct_outlier_values(write_dataset):
    values = list(range(1, 21)) + [100, 101, 102]
    dataset = write_dataset(
        "value\n" + "\n".join(map(str, values)) + "\n",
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


def test_analysis_returns_structured_error_for_invalid_parameters(write_dataset):
    dataset = write_dataset("score\n10\n20\n")

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(
            dataset,
            "descriptive_statistics",
            {"top_values_limit": 0},
        )

    assert error.value.code == "invalid_arguments"
    assert error.value.as_dict()["error"]["details"][0]["field"] == ("top_values_limit")


def test_analysis_rejects_unknown_columns(write_dataset):
    dataset = write_dataset("score\n10\n20\n")

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(
            dataset,
            "correlation",
            {"columns": ["missing", "score"]},
        )

    assert error.value.code == "invalid_columns"


def test_correlation_requires_two_numeric_columns(write_dataset):
    dataset = write_dataset("score\n10\n20\n")

    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(dataset, "correlation", {})

    assert error.value.code == "insufficient_columns"


def test_dispatcher_rejects_unsupported_function_including_forecast():
    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(None, "forecast", {})

    assert error.value.code == "unsupported_function"
    assert error.value.as_dict()["error"]["code"] == "unsupported_function"


def test_statistics_multiple_columns_and_missing_values(write_dataset):
    text = "a" * 250
    dataset = write_dataset(f"x,y,label\n1,10,{text}\n,20,{text}\n")
    columns = run_analysis_function(dataset, "descriptive_statistics", {})["result"][
        "columns"
    ]
    assert columns["x"]["missing_count"] == 1
    assert columns["x"]["std_dev"] is None
    assert columns["y"]["mean"] == 15
    assert columns["label"]["top_values"] == [{"value": text[:200] + "...", "count": 2}]


def test_statistics_preserve_dataset_error_code(write_dataset):
    dataset = write_dataset("value\n1\n")
    dataset.stored_filename = "../outside.csv"
    with pytest.raises(AnalysisFunctionError) as error:
        run_analysis_function(dataset, "descriptive_statistics", {})
    assert error.value.code == "dataset_unavailable"
