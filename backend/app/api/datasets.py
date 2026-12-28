from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from backend.app.api.dependencies import get_current_user, require_owned_dataset
from backend.app.db.database import get_db
from backend.app.db.models import Dataset, User
from backend.app.services import datasets
from backend.app.storage import FileTooLargeError


class DatasetResponse(BaseModel):
    id: int
    original_filename: str
    file_size: int
    content_type: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


router = APIRouter(prefix="/datasets", tags=["datasets"])


@router.post("", response_model=DatasetResponse, status_code=201)
def upload_dataset(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return datasets.upload_dataset(
            db,
            owner_id=current_user.id,
            filename=file.filename,
            source=file.file,
            content_type=file.content_type,
        )
    except FileTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except datasets.DatasetPersistenceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("", response_model=list[DatasetResponse])
def get_datasets(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    return datasets.list_datasets(db, current_user.id)


@router.get("/{dataset_id}", response_model=DatasetResponse)
def get_dataset(dataset: Dataset = Depends(require_owned_dataset)):
    return dataset


@router.delete("/{dataset_id}", status_code=204)
def remove_dataset(
    dataset: Dataset = Depends(require_owned_dataset), db: Session = Depends(get_db)
):
    try:
        datasets.delete_dataset(db, dataset)
    except datasets.DatasetPersistenceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return Response(status_code=204)
