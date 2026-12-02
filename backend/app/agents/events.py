"""Structured agent-execution events: the single source for the Agents (3D control room) view.

Event types: run_started, plan_created, agent_queued (queued), agent_started (started), agent_progress, retrieval_completed,
model_started, model_token, agent_completed (completed), agent_skipped (skipped), agent_failed (failed), verification_completed,
human_review_required, run_completed, run_failed (plus handoff and revision events). Each is emitted only when it happens.

Every event is emitted by the code that actually runs the agent (orchestrator / research pool / LLM layer). Nothing
here simulates activity. Events are numbered per run (`seq`), kept in memory for live subscribers and appended to
`data/agents/runs/<run_id>.jsonl` so a finished or interrupted run can be reopened after a reload or restart.

Event fields: run_id, event_id, seq, agent_id, agent_name, event_type, status, timestamp, task_summary (= message),
parent_agent_id, duration / execution_duration (ms), evidence_count (= source_count), output_reference, error_details,
model_name, data (free-form structured detail: tools, input/output summaries,
token counts, error text, handoff target). No model reasoning text is ever recorded, only summaries.
"""
import json
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from app.agents.store import state_dir

# agent statuses the UI understands
STATUSES = {"idle", "queued", "working", "completed", "failed", "waiting", "awaiting_review", "skipped"}
TERMINAL_RUN = {"completed", "declined", "failed", "error"}      # run-level statuses after which no more events come
WORKFLOW_AGENTS = ["supervisor", "legislation_research", "rules_research", "case_law_research", "legal_analysis",
                   "opposing_counsel", "citation_checker", "compliance", "explainer"]
MAX_RUNS_IN_MEMORY = 60
_lock = threading.RLock()


class RunLog:
    def __init__(self, run_id: str, question: str = ""):
        self.run_id = run_id
        self.question = question
        self.events: List[Dict[str, Any]] = []
        self.status = "running"            # queued | running | awaiting_review | completed | declined | failed
        self.started = time.time()
        self.ended: Optional[float] = None
        self.last_status: Dict[str, str] = {}      # agent_id -> last status (to close out untouched agents)

    @property
    def finished(self) -> bool:
        return self.status in TERMINAL_RUN

    def summary(self) -> Dict[str, Any]:
        return {"run_id": self.run_id, "question": self.question[:300], "status": self.status, "started": self.started,
                "ended": self.ended, "events": len(self.events)}


_runs: "OrderedDict[str, RunLog]" = OrderedDict()


def _path(run_id: str):
    d = state_dir() / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{''.join(c for c in run_id if c.isalnum() or c in '-_')}.jsonl"


def _persist(ev: Dict[str, Any]) -> None:
    try:
        with open(_path(ev["run_id"]), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass                                  # persistence is best effort; live streaming still works


def _apply_run_status(run: RunLog, ev: Dict[str, Any]) -> None:
    t = ev["event_type"]
    if t == "run_queued":
        run.status = "queued"
    elif t == "run_started":
        run.status = "running"
    elif t == "run_awaiting_review":
        run.status = "awaiting_review"
    elif t in ("run_completed", "run_failed"):
        run.status = ev["data"].get("run_status") or ("failed" if t == "run_failed" else "completed")
        run.ended = ev["timestamp"]


def _agent_name(agent_id: str) -> str:
    try:
        from app.agents import registry
        return registry.get_agent(agent_id).name
    except Exception:
        return {"user": "You"}.get(agent_id, agent_id)


def get_run(run_id: str) -> Optional[RunLog]:
    """In-memory run, else rebuilt from its jsonl file."""
    with _lock:
        run = _runs.get(run_id)
        if run:
            return run
    f = _path(run_id)
    if not f.exists():
        return None
    run = RunLog(run_id)
    try:
        for ln in f.read_text(encoding="utf-8").splitlines():
            ev = json.loads(ln)
            run.events.append(ev)
            run.last_status[ev["agent_id"]] = ev["status"]
            if ev["event_type"] == "run_started" and not run.question:
                run.question = ev["data"].get("question", "")
                run.started = ev["timestamp"]
            _apply_run_status(run, ev)
    except (OSError, ValueError, KeyError):
        return None
    if not run.finished and run.status != "awaiting_review":
        run.status = "failed"                 # process restarted mid-run: it will never finish
    with _lock:
        _runs[run_id] = run
    return run


def start_run(run_id: str, question: str) -> RunLog:
    with _lock:
        run = _runs.get(run_id) or RunLog(run_id, question)
        run.question = run.question or question
        _runs[run_id] = run
        while len(_runs) > MAX_RUNS_IN_MEMORY:
            _runs.popitem(last=False)
        return run


def emit(run_id: str, agent_id: str, event_type: str, status: str, task: str = "", *, parent: Optional[str] = None,
         duration_ms: Optional[float] = None, evidence_count: Optional[int] = None, model: Optional[str] = None,
         **data: Any) -> Dict[str, Any]:
    assert status in STATUSES or event_type.startswith("run_") or event_type == "handoff", status
    with _lock:
        run = _runs.get(run_id) or start_run(run_id, data.get("question", ""))
        seq = len(run.events) + 1
        ev = {"run_id": run_id, "event_id": f"{run_id}:{seq}", "seq": seq, "agent_id": agent_id,
              "agent_name": _agent_name(agent_id),
              "event_type": event_type, "status": status, "timestamp": round(time.time(), 3), "task_summary": task,
              "message": task, "parent_agent_id": parent, "duration": None if duration_ms is None else round(duration_ms),
              "execution_duration": None if duration_ms is None else round(duration_ms),
              "evidence_count": evidence_count, "source_count": evidence_count,
              "output_reference": data.get("output_ref"), "error_details": data.get("error"), "model_name": model,
              "data": {k: v for k, v in data.items() if v is not None}}
        run.events.append(ev)
        if event_type != "handoff":
            run.last_status[agent_id] = status
        _apply_run_status(run, ev)
        _persist(ev)
        return ev


def close_out(run_id: str, run_status: str, note: str = "", keep: tuple = ()) -> None:
    """End of run: agents that never started are reported as skipped (so the UI never shows them as pending)."""
    run = get_run(run_id)
    if not run:
        return
    for a in WORKFLOW_AGENTS:
        if a not in keep and run.last_status.get(a, "idle") in ("idle", "queued", "waiting"):
            emit(run_id, a, "skipped", "skipped", note or "Not needed for this question")


def events_after(run_id: str, after: int = 0) -> List[Dict[str, Any]]:
    run = get_run(run_id)
    if not run:
        return []
    with _lock:
        return run.events[after:]


def list_runs(limit: int = 30) -> List[Dict[str, Any]]:
    seen: Dict[str, Dict[str, Any]] = {}
    with _lock:
        for r in _runs.values():
            seen[r.run_id] = r.summary()
    d = state_dir() / "runs"
    if d.exists():
        files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
        for f in files:
            if f.stem not in seen:
                r = get_run(f.stem)
                if r:
                    seen[r.run_id] = r.summary()
    return sorted(seen.values(), key=lambda s: s["started"], reverse=True)[:limit]
