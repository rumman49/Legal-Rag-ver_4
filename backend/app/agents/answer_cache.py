"""Safe answer cache for the chat.

An answer is reused only when EVERYTHING that produced it is unchanged: the normalised question, the answer style, the
language, the agent/model/prompt configuration, the retrieval settings and the corpus itself (manifest hash, the chunk
files and the Chroma store that uploads write to). Any change gives a different key, so a stale legal answer is never
served: the entry is simply not found (and is counted as an `invalidated` miss). Only completed, verified answers are
stored: never declined, failed, cancelled or human-review-pending ones, and never follow-ups (they depend on history).

A hit does NOT create a run and emits no agent events (nothing executed); the response says `cached: true` and names
the run that produced the answer, which can be replayed from the run history. Hits and misses are counted for benchmarks.
"""
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional

from app.agents import registry
from app.agents.store import log_event
from app.core.config import BASE_DIR, settings

TTL_SECONDS = float(os.environ.get("ANSWER_CACHE_TTL_S", "600"))
MAX_ENTRIES = 200
_lock = threading.Lock()
_entries: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()   # key -> entry
_latest: Dict[str, str] = {}                                    # question-level key -> last full key (to detect invalidation)
stats = {"hits": 0, "misses": 0, "invalidated": 0, "stores": 0}


def _stat(path) -> str:
    try:
        st = os.stat(path)
        return f"{int(st.st_mtime)}:{st.st_size}"
    except OSError:
        return "-"


def corpus_fingerprint() -> str:
    """Changes when documents are added/removed/re-ingested (uploads write to Chroma's sqlite; the pipeline rewrites the
    manifest and chunk files)."""
    data = BASE_DIR / "data"
    parts = [_stat(data / "manifest.json"), _stat(os.path.join(settings.CHROMA_PERSIST_DIRECTORY, "chroma.sqlite3"))]
    try:
        manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
        parts.append(str(manifest.get("chunker_hash")))
        parts.append(_stat(data / "chunks" / str(manifest.get("chunker_hash")) / "chunks.jsonl"))
    except (OSError, ValueError):
        pass
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def config_fingerprint() -> str:
    """Agent prompts/models/enablement, global model settings, retrieval settings and experiment switches."""
    g = registry.global_settings().model_dump()
    agents = [(a.id, a.enabled, a.system_prompt, a.model, a.temperature, a.max_tokens, a.tools) for a in registry.list_agents()]
    blob = json.dumps([g, agents, settings.RETRIEVAL_MIN_SCORE, os.environ.get("LEXCREW_ABLATE", ""),
                       os.environ.get("LEXCREW_GENERAL", "1")], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _qkey(question: str, style: str, lang: str) -> str:
    return hashlib.sha1(f"{' '.join(question.lower().split())}|{style}|{lang}".encode()).hexdigest()


def make_key(question: str, style: str, lang: str = "") -> str:
    return _qkey(question, style, lang) + ":" + hashlib.sha1(
        (corpus_fingerprint() + config_fingerprint()).encode()).hexdigest()[:16]


def _record(kind: str, question: str, **extra) -> None:
    stats[kind] += 1
    try:
        log_event({"cache": kind, "question": question[:120], **extra})
    except Exception:
        pass


def lookup(question: str, style: str, lang: str = "") -> Optional[Dict[str, Any]]:
    key = make_key(question, style, lang)
    qk = key.split(":")[0]
    with _lock:
        e = _entries.get(key)
        if e and time.time() - e["time"] < TTL_SECONDS:
            _entries.move_to_end(key)
            hit = dict(e)
        else:
            hit = None
            if e:
                _entries.pop(key, None)
    if hit:
        _record("hits", question, run_id=hit["run_id"])
        return hit
    if _latest.get(qk) and _latest[qk] != key:
        _record("invalidated", question)          # same question was cached under a different corpus/config: not reused
    _record("misses", question)
    return None


def store(question: str, style: str, run_id: str, payload: Dict[str, Any], lang: str = "") -> bool:
    if payload.get("run_status") != "answered" or not payload.get("citations"):
        return False
    key = make_key(question, style, lang)
    with _lock:
        _entries[key] = {"time": time.time(), "run_id": run_id, "payload": payload,
                         "corpus": corpus_fingerprint(), "config": config_fingerprint()}
        _latest[key.split(":")[0]] = key
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)
    stats["stores"] += 1
    return True


def clear() -> None:
    with _lock:
        _entries.clear()
        _latest.clear()


def get_stats() -> Dict[str, Any]:
    total = stats["hits"] + stats["misses"]
    return {**stats, "entries": len(_entries), "hit_rate": round(stats["hits"] / total, 3) if total else None,
            "ttl_seconds": TTL_SECONDS}
