"""Acquisition pipeline:
discover -> download -> extract (PDF/HTML) -> classify + metadata (existing corpus_build) -> duplicate detection ->
version detection -> chunk + embed -> correct Chroma collection -> ingestion history.
"""
import hashlib
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from app.acquisition import fetcher
from app.acquisition.fetcher import FetchRefused
from app.acquisition.sources import Source, get_source, list_sources
from app.agents import store

logger = logging.getLogger(__name__)
HISTORY = "acquisition_history.json"
MAX_HISTORY = 2000
RAW_DIR = Path(__file__).resolve().parents[3] / "data" / "raw" / "acquired"
EXT = {"application/pdf": ".pdf", "text/html": ".html", "application/xhtml+xml": ".html", "text/plain": ".txt",
       "application/json": ".json"}
_run_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def history(limit: int = 200, source_id: str = "") -> List[Dict[str, Any]]:
    rows = store.read_json(HISTORY, [])
    if source_id:
        rows = [r for r in rows if r.get("source_id") == source_id]
    return rows[-limit:][::-1]


def _record(entry: Dict[str, Any]) -> Dict[str, Any]:
    store.update_json(HISTORY, [], lambda rows: (rows + [entry])[-MAX_HISTORY:])
    return entry


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _prior_versions(url: str, title: str, dtype: str, checksum: str) -> List[Dict[str, Any]]:
    key = _norm_title(title)
    out = []
    for r in store.read_json(HISTORY, []):
        if r.get("status") != "ingested" or r.get("checksum") == checksum or r.get("version_status") == "superseded":
            continue
        if (url and r.get("url") == url) or (key and r.get("doc_key") == key and r.get("document_type") == dtype):
            out.append(r)
    return out


def _update_meta(ids: List[str], meta: Dict[str, Any]) -> None:
    from app.rag import collections as C
    from app.rag.chroma_manager import get_vectorstore
    cols = [get_vectorstore()._collection] + [C.get_collection(n) for n in C.SPLIT if C.existing_counts().get(n) is not None]
    for col in cols:
        try:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                present = col.get(ids=part, include=[])["ids"]
                if present:
                    col.update(ids=present, metadatas=[meta] * len(present))
        except Exception:
            logger.exception("metadata update failed on %s", getattr(col, "name", "?"))


def ingest_content(src: Source, url: str, content: bytes, ctype: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Ingest downloaded bytes. Always returns a history entry; never raises."""
    from app.corpus_build.loaders import load_any
    from app.corpus_build.live_ingest import ingest_raw_docs
    checksum = hashlib.sha256(content).hexdigest()
    entry: Dict[str, Any] = {"id": checksum[:12] + str(int(time.time())), "source_id": src.id, "url": url, "checksum": checksum,
                             "retrieved_at": _now(), "status": "failed", "issuing_authority": src.name}
    try:
        for r in store.read_json(HISTORY, []):
            if r.get("checksum") == checksum and r.get("status") == "ingested":
                entry.update(status="duplicate", title=r.get("title"), duplicate_of=r["id"], document_type=r.get("document_type"))
                return _record(entry)
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        path = RAW_DIR / f"{checksum[:16]}{EXT.get(ctype, '.pdf' if content[:4] == b'%PDF' else '.html')}"
        path.write_bytes(content)
        raw_docs = list(load_any(path, type_hint=src.document_type_hint))
        meta = {"source_url": url, "doc_checksum": checksum, "retrieval_date": entry["retrieved_at"][:10],
                "issuing_authority": src.name, "acquisition_source": src.id, "ingestion_status": "ingested",
                "version": 1, "version_status": "current", **(extra or {})}
        report = ingest_raw_docs(raw_docs, type_hint=src.document_type_hint, extra_meta={d.source_file: meta for d in raw_docs})
        if not report["documents"]:
            entry.update(status="skipped", error="; ".join(s["reason"] for s in report["skipped"])[:300])
            return _record(entry)
        doc = report["documents"][0]
        dtype = doc.get("document_type") or ""
        title = doc.get("title") or path.stem
        ids = [i for d in report["documents"] for i in d["chunk_ids"]]
        prior = _prior_versions(url, title, dtype, checksum)
        version = 1 + max([p.get("version", 1) for p in prior], default=0)
        if prior:
            for p in prior:
                _update_meta(p.get("chunk_ids", []), {"status": "superseded", "version_status": "superseded",
                                                      "superseded_on": entry["retrieved_at"][:10]})
                store.update_json(HISTORY, [], lambda rows, pid=p["id"]: [dict(r, version_status="superseded") if r["id"] == pid else r for r in rows])
            _update_meta(ids, {"version": version})
        entry.update(status="ingested", title=title, doc_key=_norm_title(title), document_type=dtype, version=version,
                     version_status="current", supersedes=[p["id"] for p in prior], chunks=len(ids), chunk_ids=ids,
                     metadata=doc.get("metadata", {}), warnings=doc.get("warnings", []),
                     publication_date=doc.get("metadata", {}).get("issued_date") or doc.get("metadata", {}).get("act_year"),
                     judgment_date=doc.get("metadata", {}).get("decision_date"), citation=doc.get("metadata", {}).get("citation"))
        return _record(entry)
    except FetchRefused as e:
        entry.update(status="blocked", error=str(e))
    except Exception as e:
        logger.exception("acquisition failed for %s", url)
        entry.update(status="failed", error=f"{type(e).__name__}: {str(e)[:200]}")
    return _record(entry)


def refresh_caches() -> None:
    try:
        from app.api.routes import invalidate_corpus_cache, reset_retrieval_caches
        invalidate_corpus_cache()
        reset_retrieval_caches()
    except Exception:
        logger.exception("cache refresh failed")


def acquire_urls(source_id: str, urls: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    src = get_source(source_id)
    out = []
    with _run_lock:
        for url in (urls or src.seed_urls):
            try:
                if src.method == "crawl4ai":
                    f = crawl4ai_fetch(url, src)
                else:
                    f = fetcher.fetch(url, src)
                out.append(ingest_content(src, f.url, f.content, f.content_type))
            except FetchRefused as e:
                out.append(_record({"id": f"blk{int(time.time() * 1000)}", "source_id": src.id, "url": url, "status": "blocked",
                                    "error": str(e), "retrieved_at": _now()}))
            except Exception as e:
                out.append(_record({"id": f"err{int(time.time() * 1000)}", "source_id": src.id, "url": url, "status": "failed",
                                    "error": f"{type(e).__name__}: {str(e)[:200]}", "retrieved_at": _now()}))
    if any(r["status"] == "ingested" for r in out):
        refresh_caches()
    return out


def crawl4ai_fetch(url: str, src: Source):
    """Optional self-hosted Crawl4AI for JS pages. The *target* URL still obeys the source's host list and robots.txt."""
    target = Source(**{**src.model_dump(), "allowed_hosts": src.allowed_hosts})
    fetcher._check_url(url, target, allow_private=True)
    base = os.environ.get("CRAWL4AI_URL", src.base_url)
    with httpx.Client(timeout=120) as c:
        if src.respect_robots and not fetcher._robots_ok(url, c):
            raise FetchRefused("disallowed by robots.txt")
        r = c.post(base.rstrip("/") + "/crawl", json={"urls": [url]})
        r.raise_for_status()
        res = (r.json().get("results") or [{}])[0]
        text = res.get("markdown") if isinstance(res.get("markdown"), str) else (res.get("markdown") or {}).get("raw_markdown", "")
        if not text or fetcher.CAPTCHA_RE.search(text[:5000]):
            raise FetchRefused("blocked_human_required: empty or CAPTCHA content")
        return fetcher.Fetched(url, text.encode("utf-8"), "text/plain")


def indian_kanoon_search(query: str, max_docs: int = 5) -> List[Dict[str, Any]]:
    """Paid API (token in INDIANKANOON_TOKEN). Fetches full documents and ingests them as judgments."""
    src = get_source("indian_kanoon")
    token = os.environ.get(src.env_token, "")
    if not src.enabled:
        raise FetchRefused("indian_kanoon source is disabled")
    if not token:
        raise FetchRefused(f"{src.env_token} is not set; this paid API needs a token")
    out = []
    with httpx.Client(timeout=60, headers={"Authorization": f"Token {token}", "User-Agent": fetcher.USER_AGENT}) as c:
        r = c.post(f"{src.base_url}/search/", data={"formInput": query, "pagenum": 0})
        r.raise_for_status()
        for d in (r.json().get("docs") or [])[:max_docs]:
            tid = d.get("tid")
            time.sleep(src.rate_limit_seconds)
            rd = c.post(f"{src.base_url}/doc/{tid}/")
            rd.raise_for_status()
            j = rd.json()
            html = j.get("doc") or ""
            title = j.get("title") or d.get("title") or f"IK {tid}"
            out.append(ingest_content(src, f"https://indiankanoon.org/doc/{tid}/",
                                      f"<html><head><title>{title}</title></head><body>{html}</body></html>".encode("utf-8"),
                                      "text/html", extra={"case_title": title}))
    if any(r["status"] == "ingested" for r in out):
        refresh_caches()
    return out


# ---- scheduled ingestion (only for enabled sources that list seed URLs and a schedule) ---------------------------

def run_due(now: Optional[float] = None) -> List[str]:
    now = now or time.time()
    ran = []
    last: Dict[str, float] = store.read_json("acquisition_schedule.json", {})
    for s in list_sources():
        if s.enabled and s.schedule_hours and s.seed_urls and now - last.get(s.id, 0) >= s.schedule_hours * 3600:
            acquire_urls(s.id)
            last[s.id] = now
            ran.append(s.id)
    store.update_json("acquisition_schedule.json", {}, lambda d: {**d, **last})
    return ran


def start_scheduler(poll_seconds: int = 900) -> None:
    def loop():
        while True:
            try:
                run_due()
            except Exception:
                logger.exception("scheduler error")
            time.sleep(poll_seconds)
    threading.Thread(target=loop, daemon=True, name="acq-scheduler").start()
