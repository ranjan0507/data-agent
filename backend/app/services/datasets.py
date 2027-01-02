import logging
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app import storage
from backend.app.db.models import Dataset, Result

logger = logging.getLogger(__name__)


class DatasetPersistenceError(Exception):
    pass


def upload_dataset(
    db: Session,
    *,
    owner_id: int,
    filename: str | None,
    source: BinaryIO,
    content_type: str | None,
) -> Dataset:
    stored, original, size = storage.save_csv(filename, source)
    dataset = Dataset(
        owner_id=owner_id,
        original_filename=original,
        stored_filename=stored,
        file_size=size,
        content_type=content_type or "text/csv",
    )
    try:
        db.add(dataset)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        try:
            storage.delete_csv(stored)
        except OSError:
            logger.exception("Failed to remove uploaded CSV after database failure")
        logger.exception("Failed to save dataset metadata")
        raise DatasetPersistenceError("Could not save dataset metadata.") from exc
    # Once committed, a failed refresh must not delete the referenced CSV.
    try:
        db.refresh(dataset)
    except SQLAlchemyError as exc:
        raise DatasetPersistenceError("Could not save dataset metadata.") from exc
    return dataset


def list_datasets(db: Session, owner_id: int) -> list[Dataset]:
    return list(
        db.scalars(
            select(Dataset).where(Dataset.owner_id == owner_id).order_by(Dataset.id)
        )
    )


def get_owned_dataset(db: Session, *, dataset_id: int, owner_id: int) -> Dataset | None:
    return db.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.owner_id == owner_id)
    )


def delete_dataset(db: Session, dataset: Dataset) -> None:
    try:
        db.refresh(dataset, with_for_update=True)
        stored_filename = dataset.stored_filename
        keys = db.scalars(
            select(Result.storage_key).where(Result.dataset_id == dataset.id)
        ).all()
        db.delete(dataset)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise DatasetPersistenceError("Could not delete dataset metadata.") from exc

    csv_failed = False
    try:
        storage.delete_csv(stored_filename)
    except (OSError, ValueError):
        logger.exception("Failed to remove deleted dataset file")
        csv_failed = True

    results_failed = False
    for key in keys:
        try:
            storage.delete_result(key)
        except (OSError, ValueError):
            logger.exception("Failed to remove result file %r", key)
            results_failed = True

    if results_failed:
        raise DatasetPersistenceError(
            "Dataset metadata was deleted, but some files could not be removed."
        )
    if csv_failed:
        raise DatasetPersistenceError(
            "Dataset metadata was deleted, but its file could not be removed."
        )
