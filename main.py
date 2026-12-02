"""Legal RAG Studio - Main FastAPI Application."""
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse

# Ensure backend directory is in sys.path so 'app.*' modules resolve seamlessly
BACKEND_DIR = Path(__file__).resolve().parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.routes import router
from app.api.agents_routes import router as agents_router
from app.api.acquisition_routes import router as acquisition_router
from app.core.config import settings
from app.core.db_service import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("legal_rag")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initializes the database and pre-warms AI models once at startup."""
    init_db()

    def _prewarm():
        try:
            from app.rag.chroma_manager import get_vectorstore
            from app.rag.reranker import get_shared_reranker
            logger.info("Pre-warming embeddings and ChromaDB...")
            get_vectorstore()
            logger.info("Pre-warming FlashRank reranker...")
            get_shared_reranker()
            logger.info("Loading corpus text and building BM25 keyword index...")
            from app.rag.bm25_index import get_bm25_index
            get_bm25_index()
            logger.info("Models and vector index pre-warmed.")
        except Exception:
            logger.exception("Model pre-warming failed; the first query will load them instead")

    # Warm up in the background so the server (and the UI) answers immediately instead of after several
    # minutes. The corpus and BM25 loaders are lock-guarded, so a query that arrives early just waits for them.
    import threading
    threading.Thread(target=_prewarm, name="prewarm", daemon=True).start()
    if os.environ.get("ACQ_SCHEDULER") == "1":      # scheduled ingestion is opt-in
        from app.acquisition.pipeline import start_scheduler
        start_scheduler()
    yield


app = FastAPI(
    title="Multilingual Legal RAG Studio",
    description="RAG system for Indian law",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS is opt-in: the bundled UI is served from this same origin.
_cors_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Admin-Token"],
    )

# Register API routes
app.include_router(router)
app.include_router(agents_router)
app.include_router(acquisition_router)

@app.middleware("http")
async def no_stale_pages(request, call_next):
    """The pages are small and change often: always revalidate, so a browser never shows an old UI."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/") or request.url.path in ("/lawyer", "/coverage", "/agents"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# Mount static files directory
STATIC_DIR = Path(__file__).resolve().parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    """Serves main frontend UI."""
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "Legal RAG Studio API Backend is active. Visit /docs for OpenAPI specifications."}


@app.get("/lawyer")
def serve_lawyer():
    """Human-review desk (held answers)."""
    return FileResponse(str(STATIC_DIR / "lawyer.html"))


@app.get("/coverage")
def serve_coverage():
    """What the search index holds."""
    return FileResponse(str(STATIC_DIR / "coverage.html"))


@app.get("/settings")
def serve_settings():
    """Customisation lives in the Agent Control Center (agents, models, connectors, prompts)."""
    return RedirectResponse("/static/agents.html")


@app.get("/agents")
def serve_agents():
    """The LexCrew 3D agents room (live view of /api/agents/runs)."""
    return FileResponse(str(STATIC_DIR / "lexcrew.html"))


if __name__ == "__main__":
    import uvicorn
    app_dir = BACKEND_DIR / "app"
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_dirs=[str(app_dir)],
        reload_excludes=["*.sqlite", "*.sqlite3", "*.db", "data/*", "logs/*", "*.log", "__pycache__/*", "*.tmp"]
    )
