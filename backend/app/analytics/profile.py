from typing import Any

import duckdb

from backend.app.analytics import engine
from backend.app.db.models import Dataset
from backend.app.storage import DatasetFileError

MAX_PREVIEW_ROWS = 100
MAX_PROFILE_COLUMNS = 50
MAX_TOP_VALUES = 10


class DatasetProfileError(Exception):
    pass


def get_dataset_profile(dataset: Dataset) -> dict[str, Any]:
    try:
        # Profiling historically uses DuckDB's default resource settings.
        with engine.dataset_connection(dataset, limited=False) as connection:
            return _profile(connection)
    except DatasetFileError as exc:
        raise DatasetProfileError(str(exc)) from exc
    except (duckdb.Error, engine.DuckDBUnavailable) as exc:
        raise DatasetProfileError("Could not profile the dataset CSV.") from exc


def _profile(connection: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    types = engine.column_types(connection)
    all_columns = list(types)
    selected_columns = all_columns[:MAX_PROFILE_COLUMNS]
    quoted_columns = [engine.quote_identifier(name) for name in selected_columns]
    missing_sql = ",".join(
        f"COUNT(*) FILTER (WHERE {column} IS NULL)" for column in quoted_columns
    )
    row_count, *missing_counts = connection.execute(
        f"SELECT COUNT(*), {missing_sql} FROM _analysis_dataset"
    ).fetchone()

    numeric_summaries = engine.numeric_summaries(
        connection,
        [name for name in selected_columns if engine.is_numeric(types[name])],
    )
    profile_columns = []
    for index, name in enumerate(selected_columns):
        kind = types[name]
        description = {
            "name": name,
            "type": kind,
            "missing_count": missing_counts[index],
        }
        if name in numeric_summaries:
            description["numeric_summary"] = numeric_summaries[name]
        elif kind.upper() in {"VARCHAR", "BOOLEAN"}:
            description["top_values"] = engine.top_values(
                connection, name, MAX_TOP_VALUES
            )
        profile_columns.append(description)
    if all_columns:
        group_columns = ", ".join(engine.quote_identifier(name) for name in all_columns)
        duplicate_row_count = connection.execute(
            f"""
            SELECT COALESCE(SUM(occurrences-1),0)
            FROM(
                SELECT COUNT(*) AS occurrences
                FROM _analysis_dataset
                GROUP BY {group_columns}
                HAVING COUNT(*)>1
            ) duplicate_groups
            """
        ).fetchone()[0]
    else:
        duplicate_row_count = 0

    preview_columns = ", ".join(quoted_columns)
    preview_rows = connection.execute(
        f"SELECT {preview_columns} FROM _analysis_dataset LIMIT ?", [MAX_PREVIEW_ROWS]
    ).fetchall()

    preview = [
        {
            name: engine.preview_value(value)
            for name, value in zip(selected_columns, row)
        }
        for row in preview_rows
    ]

    return {
        "row_count": row_count,
        "column_count": len(all_columns),
        "columns_truncated": len(all_columns) > MAX_PROFILE_COLUMNS,
        "columns": profile_columns,
        "duplicate_row_count": duplicate_row_count,
        "preview": preview,
        "preview_truncated": row_count > MAX_PREVIEW_ROWS,
    }
