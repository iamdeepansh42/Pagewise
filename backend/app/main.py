from contextlib import asynccontextmanager
import logging
from pathlib import Path
from threading import Event, Thread

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .db import initialize_database, SessionLocal
from .services import ingestion_worker
from .routers import auth, chat, documents

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    logger.warning(
        "Gemini integration configured=%s model=%s embedding_model=%s dimensions=%s",
        settings.gemini_enabled,
        settings.gemini_model,
        settings.gemini_embedding_model,
        settings.gemini_embedding_dimensions,
    )
    wake = app.state.ingest = Event()
    stop = Event()
    worker = Thread(target=ingestion_worker, args=(wake, stop, SessionLocal), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        wake.set()


app = FastAPI(title="Pagewise API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(chat.router)


@app.get("/health")
def health():
    return {"status": "ok"}
