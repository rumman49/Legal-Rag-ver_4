"""Background execution of multi-agent runs, so a client can subscribe to a run's events while it is still running.

Several questions may be submitted at once. At most AGENT_MAX_CONCURRENT_RUNS execute together (default 2: the local
Ollama server serialises generation anyway); the rest wait as `run_queued` and start in arrival order.
"""
import json
import logging
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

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


def submit(question: str, languages: Optional[List[str]] = None, explain: Optional[bool] = None,
           use_external: bool = False) -> str:
    from app.agents.orchestrator import run_multi_agent
    run_id = uuid.uuid4().hex[:12]
    events.start_run(run_id, question)
    got = _sem.acquire(blocking=False)
    if not got:
        events.emit(run_id, "supervisor", "run_queued", "queued", "Waiting for a free execution slot",
                    question=question[:500])

    def work():
        try:
            if not got:
                _sem.acquire()
            result = run_multi_agent(question, languages=languages, explain=explain, use_external=use_external,
                                     run_id=run_id)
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
            _sem.release()

    threading.Thread(target=work, name=f"agent-run-{run_id}", daemon=True).start()
    return run_id
