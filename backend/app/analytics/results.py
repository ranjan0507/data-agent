import json
import logging
from contextlib import closing
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy import select,update
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage
from backend.app.analytics.engine import execute_sql
from backend.app.analytics.functions import run_analysis_function
from backend.app.db import database
from backend.app.db.models import AnalysisRecord, Result, Conversation, Dataset
from backend.app.services.conversations import get_owned_conversation
from backend.app.services.datasets import get_owned_dataset

logger = logging.getLogger(__name__)

MAX_PREVIEW_ROWS = 100
MAX_PREVIEW_BYTES = 64 * 1024


def _mark_failed(analysis_id: int, storage_key: str | None) -> None:
    try:
        with database.SessionLocal() as db:
            statement = (
                update(AnalysisRecord)
                .where(
                    AnalysisRecord.id == analysis_id, AnalysisRecord.status == "running"
                )
                .values(status="failed")
            )
            updated = db.execute(statement)
            db.commit()
            # A commit may have succeeded before its acknowledgement failed.
            if updated.rowcount != 1:
                return

    except SQLAlchemyError:
        logger.exception("Could not mark analysis %s as failed.", analysis_id)
        return

    if storage_key is not None:
        try:
            storage.delete_result(storage_key)
        except OSError:
            logger.exception("Could not remove result file %s.", storage_key)


def execute_and_store(
    *,
    owner_id: int,
    dataset_id: int,
    conversation_id: int,
    query: str | None = None,
    function_name: str | None = None,
    parameters: dict[str, Any] | None = None,
) -> str:
    if (query is None) == (function_name is None):
        raise ValueError("Provide exactly one SQL query or analytical function.")
    if query is not None and parameters is not None:
        raise ValueError("Function parameters cannot be supplied with SQL.")
    if parameters is None:
        parameters = {}

    with database.SessionLocal() as db:
        dataset = get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
        if dataset is None:
            raise PermissionError("Dataset not found.")
        conversation = get_owned_conversation(
            db, conversation_id=conversation_id, owner_id=owner_id
        )
        if conversation is None or conversation.dataset_id != dataset_id:
            raise PermissionError("Conversation not found.")
        if query is not None:
            operation_type = "sql"
            operation_details = {"query": query}
        else:
            operation_type = "function"
            operation_details = {
                "function_name": function_name,
                "parameters": parameters,
            }
        record = AnalysisRecord(
            dataset_id=dataset_id,
            conversation_id=conversation_id,
            operation_type=operation_type,
            operation_details=operation_details,
            status="running",
        )
        db.add(record)
        db.flush()
        analysis_id = record.id
        # Keep loaded attributes available without a transaction during execution.
        db.expunge(dataset)
        db.commit()

        storage_key = None

        try:
            if query is not None:
                with execute_sql(dataset, query) as (names, types, rows):
                    columns = [
                        {"name": name, "type": column_type}
                        for name, column_type in zip(names, types, strict=True)
                    ]
                    storage_key, row_count = storage.save_result(rows)
            else:
                assert function_name is not None
                output = run_analysis_function(dataset, function_name, parameters)
                columns = [{"name": "result", "type": "JSON"}]
                storage_key, row_count = storage.save_result([[output["result"]]])
            result = Result(
                analysis_record_id=analysis_id,
                dataset_id=dataset_id,
                conversation_id=conversation_id,
                columns=columns,
                row_count=row_count,
                storage_key=storage_key,
            )
            db.add(result)
            record.status = "completed"
            db.flush()
            result_id = result.id
            db.commit()
            return result_id

        except BaseException:
            db.rollback()
            _mark_failed(analysis_id, storage_key)
            raise

def get_owned_result(
        db:Session,
        *,
        owner_id:int,
        dataset_id:int,
        conversation_id:int,
        result_id:str
)->Result|None:
    return db.scalar(
        select(Result)
        .join(Conversation,Result.conversation_id==Conversation.id)
        .join(Dataset,Conversation.dataset_id==Dataset.id)
        .where(
            Result.id==result_id,
            Result.dataset_id==dataset_id,
            Result.conversation_id==conversation_id,
            Dataset.id==dataset_id,
            Dataset.owner_id==owner_id
		)
	)

def _json_size(value: Any) -> int:
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return len(text.encode("utf-8"))


def get_result_preview(
    *,
    owner_id: int,
    dataset_id: int,
    conversation_id: int,
    result_id: str,
    limit: int = 20,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= MAX_PREVIEW_ROWS:
        raise ValueError(f"Preview limit must be between 1 and {MAX_PREVIEW_ROWS}.")

    with database.SessionLocal() as db:
        result = get_owned_result(
            db,
            owner_id=owner_id,
            dataset_id=dataset_id,
            conversation_id=conversation_id,
            result_id=result_id
		)
        if result is None:
            raise PermissionError("Result not found.")
        columns=result.columns
        total=result.row_count
        key=result.storage_key

    preview = {
        "result_id": result_id,
        "columns": columns,
        "row_count": total,
        "returned_row_count": 0,
        "truncated": total > 0,
        "rows": [],
    }
    if _json_size(preview) > MAX_PREVIEW_BYTES:
        raise ValueError("Result metadata exceeds the preview size limit.")

    rows = []
    row_bytes = 0
    with closing(storage.read_result(key)) as source:
        for count in range(1, min(limit, total) + 1):
            row = next(source, None)
            if row is None or len(row) != len(columns):
                raise ValueError("Stored result does not match its metadata.")

            row_bytes += _json_size(row) + (1 if rows else 0)
            header = dict(preview, returned_row_count=count, truncated=count < total)
            if _json_size(header) + row_bytes > MAX_PREVIEW_BYTES:
                break

            rows.append(row)
            preview = header

        if len(rows) == total and next(source, None) is not None:
            raise ValueError("Stored result does not match its metadata.")

    preview["rows"] = rows
    return preview
