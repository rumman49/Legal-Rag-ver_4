"""Background execution of multi-agent runs, so a client can subscribe to a run's events while it is still running.

Several questions may be submitted at once. At most AGENT_MAX_CONCURRENT_RUNS execute together (default 2: the local
Ollama server serialises generation anyway); the rest wait as `run_queued` and start in arrival order.
"""
import json
import logging
import os
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

from app.agents import events
from app.agents.store import state_dir

logger = logging.getLogger(__name__)
_sem = threading.BoundedSemaphore(max(1, int(os.environ.get("AGENT_MAX_CONCURRENT_RUNS", "2"))))


def _result_path(run_id: str):
    return state_dir() / "runs" / f"{''.join(c for c in run_id if c.isalnum() or c in '-_')}.result.json"


def get_result(run_id: str) -> Optional[Dict[str, Any]]:
    f = _result_path(run_id)
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except (OSError, ValueError):
        return None


_results: Dict[str, Dict[str, Any]] = {}      # run_id -> result, kept in memory too (the chat waits on it)
_errors: Dict[str, str] = {}


def peek_result(run_id: str) -> Optional[Dict[str, Any]]:
    return _results.get(run_id) or get_result(run_id)


def run_error(run_id: str) -> Optional[str]:
    return _errors.get(run_id)


_lock = threading.Lock()
_active: Dict[str, str] = {}                  # dedupe key -> run_id while that run is still executing
_by_request: Dict[str, str] = {}              # client request id -> run_id (a retried POST returns the same run)
RUN_TIMEOUT_S = float(os.environ.get("AGENT_RUN_TIMEOUT_S", "900"))     # hard wall-clock cap per run


def _dedupe_key(question: str, style: Optional[str], owner: str) -> str:
    return f"{owner}|{style or ''}|{' '.join((question or '').lower().split())}"


def cancel(run_id: str) -> bool:
    """Stops a run at its next checkpoint (a stage boundary or the next generated token)."""
    return events.request_cancel(run_id)


def submit_ex(question: str, languages: Optional[List[str]] = None, explain: Optional[bool] = None,
              use_external: bool = False, *, style: Optional[str] = None, scribe: bool = False, kind: str = "production",
              owner: str = "", request_id: Optional[str] = None) -> Tuple[str, bool]:
    """Starts a run in the background and returns (run_id, created). A retry with the same `request_id`, or the same
    question/style/owner while that run is still executing, returns the EXISTING run instead of starting another."""
    from app.agents import orchestrator
    key = _dedupe_key(question, style, owner)
    with _lock:
        if request_id and request_id in _by_request:
            return _by_request[request_id], False
        if kind == "production" and key in _active:
            return _active[key], False
        run_id = uuid.uuid4().hex[:12]
        _active[key] = run_id
        if request_id:
            _by_request[request_id] = run_id
            while len(_by_request) > 500:
                _by_request.pop(next(iter(_by_request)))
    events.start_run(run_id, question, kind=kind, owner=owner)
    got = _sem.acquire(blocking=False)
    if not got:
        events.emit(run_id, "supervisor", "run_queued", "queued", "Waiting for a free execution slot",
                    question=question[:500])
    timer = threading.Timer(RUN_TIMEOUT_S, lambda: events.request_cancel(run_id))
    timer.daemon = True

    def work():
        try:
            if not got:
                _sem.acquire()
            timer.start()
            result = orchestrator.run_multi_agent(question, languages=languages, explain=explain, use_external=use_external,
                                                  run_id=run_id, style=style, scribe=scribe, kind=kind, owner=owner)
            _results[run_id] = result
            while len(_results) > 50:
                _results.pop(next(iter(_results)))
            try:
                _result_path(run_id).parent.mkdir(parents=True, exist_ok=True)
                _result_path(run_id).write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
            except OSError:
                logger.warning("could not persist result of run %s", run_id)
        except Exception:
            logger.exception("agent run %s failed", run_id)         # run_failed was already emitted
            _errors[run_id] = "the agent run crashed"
        finally:
            timer.cancel()
            with _lock:
                if _active.get(key) == run_id:
                    del _active[key]
            _sem.release()

    threading.Thread(target=work, name=f"agent-run-{run_id}", daemon=True).start()
    return run_id, True


def submit(question: str, languages: Optional[List[str]] = None, explain: Optional[bool] = None,
           use_external: bool = False, **kw) -> str:
    return submit_ex(question, languages, explain, use_external, **kw)[0]
