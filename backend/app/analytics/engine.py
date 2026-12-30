import json
import math
import threading
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Iterator
from time import monotonic

import duckdb

from backend.app.analytics.sql_validator import SQLValidationError, validate_sql
from backend.app.db.models import Dataset
from backend.app.storage import (
    DatasetFileError,
    get_dataset_path,
)

MAX_RESULT_ROWS = 1000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
QUERY_TIMEOUT_SECONDS = 5
FETCH_BATCH_SIZE = 1000

class SQLExecutionError(Exception):
    pass


class SQLQueryTimeoutError(SQLExecutionError):
    pass


NUMERIC_TYPES = {
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "FLOAT",
    "DOUBLE",
    "REAL",
    "DECIMAL",
}


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def column_types(connection: duckdb.DuckDBPyConnection) -> dict[str, str]:
    rows = connection.execute("DESCRIBE _analysis_dataset").fetchall()
    return {row[0]: str(row[1]) for row in rows}


def is_numeric(type_name: str) -> bool:
    base_type = type_name.split("(", maxsplit=1)[0].upper()
    return base_type in NUMERIC_TYPES


class DuckDBUnavailable(Exception):
    pass


def _connect(*, limited: bool = True) -> duckdb.DuckDBPyConnection:
    config = {"memory_limit": "512MB", "threads": "1"} if limited else {}
    try:
        return duckdb.connect(":memory:", config=config)
    except duckdb.Error as exc:
        raise DuckDBUnavailable("Could not initialize DuckDB.") from exc


@contextmanager
def dataset_connection(
    dataset: Dataset, *, limited: bool = True
) -> Iterator[duckdb.DuckDBPyConnection]:
    """CSV view for trusted internal queries only. Model SQL needs an isolated table."""
    path = get_dataset_path(dataset.stored_filename)
    connection = _connect(limited=limited)
    try:
        connection.read_csv(str(path), auto_detect=True).create_view(
            "_analysis_dataset"
        )
        yield connection
    finally:
        connection.close()


def preview_value(value: Any) -> Any:
    value = json_value(value)
    if isinstance(value, str) and len(value) > 200:
        return value[:200] + "..."
    return value


def json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")

def _iter_rows(
        cursor: duckdb.DuckDBPyConnection,
        deadline: float
)-> Iterator[list[Any]]:
    while True:
        if monotonic() >= deadline:
            raise SQLQueryTimeoutError(
                f"SQL execution exceeded {QUERY_TIMEOUT_SECONDS} seconds."
            )
        batch=cursor.fetchmany(FETCH_BATCH_SIZE)
        if monotonic()>=deadline:
            raise SQLQueryTimeoutError(
                f"SQL execution exceeded {QUERY_TIMEOUT_SECONDS} seconds."
            )
        if not batch:
            break
        for row in batch:
            yield json_value(row)

@contextmanager
def execute_sql(
    dataset: Dataset,
    query: str
)->Iterator[tuple[list[str],list[str],Iterator[list[Any]]]]:
    try:
        validated_sql=validate_sql(query)
        dataset_path=get_dataset_path(dataset.stored_filename)
    except (SQLValidationError,DatasetFileError) as exc:
        raise SQLExecutionError(str(exc)) from exc

    try:
        connection=_connect()
    except DuckDBUnavailable as exc:
        raise SQLExecutionError(str(exc)) from exc

    timed_out=threading.Event()
    lock=threading.Lock()
    connection_closed=False
    deadline=monotonic()+QUERY_TIMEOUT_SECONDS

    def interrupt_query()->None:
        with lock:
            if not connection_closed:
                timed_out.set()
                connection.interrupt()

    timer = threading.Timer(
        QUERY_TIMEOUT_SECONDS,
        interrupt_query
    )

    timer.start()

    try:
        connection.read_csv(
            str(dataset_path),
            auto_detect=True
        ).create_view("_dataset_source")
        connection.execute(
            'CREATE TEMP TABLE "_dataset"'
            'AS SELECT * FROM "_dataset_source"'
        )
        connection.execute('DROP VIEW "_dataset_source"')
        connection.execute("SET enable_external_access=false")

        if timed_out.is_set() or monotonic() >= deadline:
            raise SQLQueryTimeoutError(
                f"SQL execution exceeded {QUERY_TIMEOUT_SECONDS} seconds."
            )
        cursor = connection.execute(validated_sql)
        if cursor.description is None:
            raise SQLExecutionError(
                "The SQL query did not return tabular results."
            )
        columns=[
            description[0]
            for description in cursor.description
        ]
        column_types=[
            str(description[1])
            for description in cursor.description
        ]
        rows=_iter_rows(cursor,deadline)
        yield columns, column_types, rows

    except duckdb.Error as exc:
        if timed_out.is_set() or monotonic()>=deadline:
            raise SQLQueryTimeoutError(
                f"SQL execution exceeded {QUERY_TIMEOUT_SECONDS} seconds."
            ) from exc
        raise SQLExecutionError(
            "DuckDB could not execute the SQL query."
        ) from exc
    finally:
        timer.cancel()
        with lock:
            connection_closed=True
            connection.close()

def run_sql(dataset: Dataset, query: str) -> dict[str, Any]:
    with execute_sql(dataset,query) as (columns,column_types,rows):
        response: dict[str,Any]={
            "columns":columns,
            "column_types":column_types,
            "rows":[],
            "returned_row_count":0,
            "truncated":False
        }

        current_size=len(_json_bytes(response))
        if current_size>MAX_RESPONSE_BYTES:
            raise SQLExecutionError(
                "Result metadata exceeds the response-size limit."
            )

        for row in rows:
            if response["returned_row_count"]>=MAX_RESULT_ROWS:
                response["truncated"]=True
                break

            encoded_row=_json_bytes(row)
            next_count=response["returned_row_count"]+1
            separator_size=1 if response["rows"] else 0
            count_size_increase=(
                len(str(next_count)) - len(str(response["returned_row_count"]))
            )
            next_size = (
                current_size
                + separator_size
                + len(encoded_row)
                + count_size_increase
            )

            if next_size>MAX_RESPONSE_BYTES:
                if not response["rows"]:
                    raise SQLExecutionError(
                        "A result row exceeds the response-size limit."
                    )
                response["truncated"]=True
                break
            response["rows"].append(row)
            response["returned_row_count"]=next_count
            current_size=next_size

        if len(_json_bytes(response))>MAX_RESPONSE_BYTES:
            raise SQLExecutionError(
                "Result exceeds the response-size limit."
            )
        return response

def numeric_summaries(
    connection: duckdb.DuckDBPyConnection, names: list[str]
) -> dict[str, dict[str, Any]]:
    """Compute all requested summaries in one scan."""
    if not names:
        return {}
    aggregates = {
        "count": "COUNT",
        "min": "MIN",
        "max": "MAX",
        "mean": "AVG",
        "median": "MEDIAN",
        "std_dev": "STDDEV_SAMP",
    }
    expressions = [
        f"{aggregate}({quote_identifier(name)})"
        for name in names
        for aggregate in aggregates.values()
    ]
    row = connection.execute(
        f"SELECT {', '.join(expressions)} FROM _analysis_dataset"
    ).fetchone()
    values = iter(row)
    return {
        name: {key: json_value(next(values)) for key in aggregates} for name in names
    }


def top_values(
    connection: duckdb.DuckDBPyConnection, name: str, limit: int
) -> list[dict[str, Any]]:
    column = quote_identifier(name)
    rows = connection.execute(
        f"""
        SELECT CAST({column} AS VARCHAR), COUNT(*) AS frequency
        FROM _analysis_dataset
        WHERE {column} IS NOT NULL
        GROUP BY {column}
        ORDER BY frequency DESC, 1 ASC
        LIMIT ?
    """,
        [limit],
    ).fetchall()
    return [{"value": preview_value(value), "count": count} for value, count in rows]
