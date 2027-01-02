from fastapi import FastAPI

from backend.app.api.auth import router as auth_router
from backend.app.api.conversations import router as conversation_router
from backend.app.api.datasets import router as dataset_router
from backend.app.api.health import router as health_router
from backend.app.api.results import router as results_router

app = FastAPI(title="Conversational Data API")

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(dataset_router)
app.include_router(conversation_router)
app.include_router(results_router)

@app.get("/")
def hello():
    return {"message": "Backend is running"}
