from itertools import chain
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from backend.app.analytics import results
from backend.app.api.dependencies import (
	get_current_user,
	require_owned_conversation,
)
from backend.app.db.models import Conversation,User

router = APIRouter(
	prefix="/conversations/{conversation_id}/results",
	tags=["results"]
)

class ResultPage(BaseModel):
	result_id:str
	columns:list[dict[str,str]]
	row_count:int
	page:int
	page_size:int
	total_pages:int
	rows:list[list[Any]]

def result_scope(
		result_id:str,
		conversation:Conversation=Depends(
			require_owned_conversation
		),
		user:User=Depends(get_current_user)
)->dict[str,Any]:
	return {
		"owner_id":user.id,
		"dataset_id":conversation.dataset_id,
		"conversation_id":conversation.id,
		"result_id":result_id
	}


@router.get("/{result_id}",response_model=ResultPage)
def read_page(
	page:int=Query(1,ge=1),
	page_size:int=Query(
		100,
		ge=1,
		le=results.MAX_PAGE_SIZE
	),
	scope:dict=Depends(result_scope)
):
	try:
		return results.get_result_page(
			**scope,
			page=page,
			page_size=page_size
		)
	except (PermissionError,FileNotFoundError) as exc:
		raise HTTPException(
			status_code=404,
			detail="Result not found."
		) from exc
	except (ValueError,OSError) as exc:
		raise HTTPException(
			status_code=500,
			detail="Could not read result."
		) from exc

@router.get("/{result_id}/download",response_class=StreamingResponse)
def download_csv(scope:dict=Depends(result_scope)):
	chunks=results.iter_result_csv(**scope)
	try:
		first=next(chunks)
	except (PermissionError,FileNotFoundError) as exc:
		raise HTTPException(
			status_code=404,
			detail="Result not found."
		) from exc
	except (ValueError, OSError, StopIteration) as exc:
		raise HTTPException(
			status_code=500,
			detail="Result not found."
		) from exc
	except (ValueError, OSError, StopIteration) as exc:
		raise HTTPException(
			status_code=500,
			detail="Could not read result."
		) from exc
	return StreamingResponse(
		chain([first],chunks),
		media_type="text/csv",
		headers={
			"Content-Disposition":(
				'attachment; filename="result.csv"'
			),
			"Cache-Control":"private, no-store"
		},
		background=BackgroundTask(chunks.close)
	)