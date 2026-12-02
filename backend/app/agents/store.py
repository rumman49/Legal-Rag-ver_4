"""Small JSON-file persistence for agent config, prompt history, logs and review tasks (under data/agents)."""
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

from app.core.config import BASE_DIR

_lock = threading.RLock()


def state_dir() -> Path:
    p = Path(os.environ.get("AGENT_STATE_DIR") or (BASE_DIR / "data" / "agents"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read(name: str, default: Any) -> Any:
    f = state_dir() / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, data: Any) -> None:
    f = state_dir() / name
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def update_json(name: str, default: Any, fn: Callable[[Any], Any]) -> Any:
    """Read-modify-write under a process lock. fn mutates and returns the new value."""
    with _lock:
        data = fn(_read(name, default))
        _write(name, data)
        return data


def read_json(name: str, default: Any) -> Any:
    with _lock:
        return _read(name, default)


SECRET_HINTS = ("key", "token", "secret", "authorization", "password")


def redact(obj: Any) -> Any:
    """Never let secrets reach logs: mask values of sensitive-looking keys."""
    if isinstance(obj, dict):
        return {k: ("***" if any(h in str(k).lower() for h in SECRET_HINTS) else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def log_event(event: Dict[str, Any]) -> None:
    event = {"ts": round(time.time(), 3), **redact(event)}
    with _lock:
        with open(state_dir() / "logs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")


def read_logs(limit: int = 100, agent_id: str = "", run_id: str = "") -> List[Dict[str, Any]]:
    f = state_dir() / "logs.jsonl"
    if not f.exists():
        return []
    with _lock:
        lines = f.read_text(encoding="utf-8").splitlines()[-5000:]
    out = []
    for ln in reversed(lines):
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if (agent_id and e.get("agent") != agent_id) or (run_id and e.get("run_id") != run_id):
            continue
        out.append(e)
        if len(out) >= limit:
            break
    return out
