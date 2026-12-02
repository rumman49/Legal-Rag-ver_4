"""Admin API for the legal data acquisition hub and the split Chroma collections."""
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from app.acquisition import pipeline
from app.acquisition.fetcher import FetchRefused
from app.acquisition.sources import Source, get_source, list_sources, public_view, save_source
from app.api.agents_routes import admin
from app.rag import collections as C

router = APIRouter(prefix="/api/acquisition", dependencies=admin)


class RunBody(BaseModel):
    urls: Optional[List[str]] = None


class SearchBody(BaseModel):
    query: str
    max_docs: int = 5


@router.get("/sources")
def sources():
    return [public_view(s) for s in list_sources()]


@router.put("/sources/{sid}")
def put_source(sid: str, patch: Dict[str, Any]):
    try:
        cur = get_source(sid).model_dump()
    except KeyError:
        cur = {"id": sid, "name": patch.get("name", sid)}
    patch.pop("id", None)
    try:
        return public_view(save_source(Source(**{**cur, **patch, "id": sid})))
    except (ValidationError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/sources/{sid}/run")
def run_source(sid: str, body: RunBody):
    try:
        get_source(sid)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown source")
    return pipeline.acquire_urls(sid, body.urls)


@router.post("/indian_kanoon/search")
def ik_search(body: SearchBody):
    try:
        return pipeline.indian_kanoon_search(body.query, min(body.max_docs, 10))
    except FetchRefused as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/history")
def history(limit: int = 100, source_id: str = ""):
    rows = pipeline.history(limit, source_id)
    return [{k: v for k, v in r.items() if k != "chunk_ids"} for r in rows]


@router.post("/schedule/run-due")
def run_due():
    return {"ran": pipeline.run_due()}


@router.get("/collections")
def collections():
    return {"counts": C.existing_counts(), "split_ready": C.split_ready(refresh=True)}
