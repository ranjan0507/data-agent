from typing import Any, Callable

import duckdb
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from backend.app.analytics.engine import (
    DuckDBUnavailable,
    column_types,
    dataset_connection,
    is_numeric,
    json_value,
    numeric_summaries,
    quote_identifier,
    top_values,
)
from backend.app.db.models import Dataset
from backend.app.storage import DatasetFileError

MAX_ANALYSIS_COLUMNS = 50


class AnalysisFunctionError(Exception):
    """Expected, structured error from an analysis operation."""

    def __init__(
        self, code: str, message: str, details: list[dict[str, str]] | None = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []

    def as_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


class AnalysisParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CorrelationParameters(AnalysisParameters):
    columns: list[str] | None = Field(default=None, min_length=2, max_length=20)

    @field_validator("columns")
    @classmethod
    def validate_columns(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            if not value:
                raise ValueError("Provide at least one column.")
            if len(value) != len(set(value)):
                raise ValueError("Column names must not contain duplicates.")
        return value


def validate_parameters[T: AnalysisParameters](
    model: type[T], values: dict[str, Any]
) -> T:
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        details = [
            {
                "field": ".".join(str(part) for part in error["loc"]),
                "message": error["msg"],
            }
            for error in exc.errors()
        ]
        raise AnalysisFunctionError(
            "invalid_arguments", "Function arguments are invalid.", details
        ) from exc


def resolve_columns(
    available: dict[str, str],
    requested: list[str] | None,
    *,
    numeric_only: bool = False,
    default_limit: int = MAX_ANALYSIS_COLUMNS,
    max_columns: int = MAX_ANALYSIS_COLUMNS,
) -> list[str]:
    if requested is None:
        selected = [
            name
            for name, kind in available.items()
            if not numeric_only or is_numeric(kind)
        ][:default_limit]
    else:
        selected = requested
        unknown = [name for name in selected if name not in available]
        if unknown:
            raise AnalysisFunctionError(
                "invalid_columns",
                "One or more requested columns do not exist.",
                [{"field": "columns", "message": name} for name in unknown],
            )
    if len(selected) > max_columns:
        raise AnalysisFunctionError(
            "too_many_columns", f"Select no more than {max_columns} columns."
        )

    if numeric_only:
        non_numeric = [name for name in selected if not is_numeric(available[name])]
        if non_numeric:
            raise AnalysisFunctionError(
                "invalid_columns",
                "This function requires numeric columns.",
                [{"field": "columns", "message": name} for name in non_numeric],
            )
    return selected


class DescriptiveStatisticsParameters(AnalysisParameters):
    columns: list[str] | None = Field(default=None, max_length=MAX_ANALYSIS_COLUMNS)
    top_values_limit: int = Field(default=10, ge=1, le=10)


def descriptive_statistics(dataset: Dataset, values: dict[str, Any]) -> dict[str, Any]:
    params = validate_parameters(DescriptiveStatisticsParameters, values)
    with dataset_connection(dataset) as connection:
        available = column_types(connection)
        selected = resolve_columns(available, params.columns)
        numeric = numeric_summaries(
            connection, [name for name in selected if is_numeric(available[name])]
        )
        summaries = {}
        row_count = connection.execute(
            "SELECT COUNT(*) FROM _analysis_dataset"
        ).fetchone()[0]
        for name in selected:
            if name in numeric:
                summary = numeric[name]
                summaries[name] = {
                    "type": "numeric",
                    "missing_count": row_count - summary["count"],
                    **summary,
                }
            else:
                column = quote_identifier(name)
                distinct, missing = connection.execute(f"""
                    SELECT COUNT(DISTINCT {column}), COUNT(*) FILTER (WHERE {column} IS NULL)
                    FROM _analysis_dataset
                """).fetchone()
                summaries[name] = {
                    "type": "categorical",
                    "distinct_count": distinct,
                    "missing_count": missing,
                    "top_values": top_values(connection, name, params.top_values_limit),
                }
        return {
            "columns": summaries,
            "columns_truncated": params.columns is None
            and len(available) > len(selected),
        }


def correlation(dataset: Dataset, values: dict[str, Any]) -> dict[str, Any]:
    params = validate_parameters(CorrelationParameters, values)
    with dataset_connection(dataset) as connection:
        available = column_types(connection)
        columns = resolve_columns(
            available,
            params.columns,
            numeric_only=True,
            default_limit=20,
            max_columns=20,
        )
        if len(columns) < 2:
            raise AnalysisFunctionError(
                "insufficient_columns",
                "Correlation requires at least two numeric columns.",
            )
        expression = [
            f"CORR({quote_identifier(left)},{quote_identifier(right)})"
            for left in columns
            for right in columns
        ]
        coefficients = connection.execute(
            f"SELECT {', '.join(expression)} FROM _analysis_dataset"
        ).fetchone()

        matrix = {
            left: {
                right: json_value(coefficients[i * len(columns) + j])
                for j, right in enumerate(columns)
            }
            for i, left in enumerate(columns)
        }
        return {"method": "pearson", "columns": columns, "matrix": matrix}


MAX_OUTLIERS = 100


class OutlierParameters(AnalysisParameters):
    columns: list[str] | None = Field(default=None, max_length=MAX_ANALYSIS_COLUMNS)
    limit: int = Field(default=MAX_OUTLIERS, ge=1, le=MAX_OUTLIERS)


def outlier_detection(dataset: Dataset, values: dict[str, Any]) -> dict[str, Any]:
    params = validate_parameters(OutlierParameters, values)
    with dataset_connection(dataset) as connection:
        available = column_types(connection)
        columns = resolve_columns(available, params.columns, numeric_only=True)
        results: dict[str, Any] = {}
        for name in columns:
            column = quote_identifier(name)
            q1, q3 = connection.execute(
                f"""
                SELECT QUANTILE_CONT({column},0.25),
                        QUANTILE_CONT({column},0.75)
                FROM _analysis_dataset
                """
            ).fetchone()
            if q1 is None or q3 is None:
                results[name] = {
                    "lower_fence": None,
                    "upper_fence": None,
                    "outlier_count": 0,
                    "outliers": [],
                    "truncated": False,
                }
                continue
            spread = q3 - q1
            lower = q1 - 1.5 * spread
            upper = q3 + 1.5 * spread
            condition = f"({column}< ? OR {column}> ?)"
            outlier_count = connection.execute(
                f"SELECT COUNT(*) FROM _analysis_dataset WHERE {condition}",
                [lower, upper],
            ).fetchone()[0]

            rows = connection.execute(
                f"""
                SELECT {column}, COUNT(*)
                FROM _analysis_dataset
                WHERE {condition}
                GROUP BY {column}
                ORDER BY {column}
                LIMIT ?
                """,
                [lower, upper, params.limit + 1],
            ).fetchall()

            results[name] = {
                "lower_fence": json_value(lower),
                "upper_fence": json_value(upper),
                "outlier_count": outlier_count,
                "outliers": [
                    {"value": json_value(value), "count": count}
                    for value, count in rows[: params.limit]
                ],
                "truncated": len(rows) > params.limit,
            }
        return {"method": "iqr", "columns": results}


AnalysisRunner = Callable[[Dataset, dict[str, Any]], dict[str, Any]]

_ANALYSES: dict[str, AnalysisRunner] = {
    "descriptive_statistics": descriptive_statistics,
    "correlation": correlation,
    "outlier_detection": outlier_detection,
}


def run_analysis_function(
    dataset: Dataset, function_name: str, parameters: dict[str, Any]
) -> dict[str, Any]:
    runner = _ANALYSES.get(function_name)
    if runner is None:
        raise AnalysisFunctionError(
            "unsupported_function",
            "The requested analytical function is not supported.",
        )

    try:
        result = runner(dataset, parameters)
    except DatasetFileError as exc:
        raise AnalysisFunctionError("dataset_unavailable", str(exc)) from exc
    except DuckDBUnavailable as exc:
        raise AnalysisFunctionError("analysis_unavailable", str(exc)) from exc
    except duckdb.Error as exc:
        raise AnalysisFunctionError(
            "analysis_failed", "DuckDB could not execute the analysis."
        ) from exc
    return {"function": function_name, "result": result}
