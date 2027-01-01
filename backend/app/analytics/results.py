import logging
from typing import Any

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from backend.app import storage
from backend.app.analytics.engine import execute_sql
from backend.app.analytics.functions import run_analysis_function
from backend.app.db import database
from backend.app.db.models import AnalysisRecord, Result
from backend.app.services.conversations import get_owned_conversation
from backend.app.services.datasets import get_owned_dataset

logger = logging.getLogger(__name__)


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
