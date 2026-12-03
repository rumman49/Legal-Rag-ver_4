"""Serialises GPU inference and survives a transient CUDA out-of-memory.

Why: on an 8 GB card shared with Ollama, a second process (another benchmark or server started during a 5-configuration ablation at
14:55) pushed the card out of memory two minutes later: 76 `CUDA out of memory` errors in the research agents, starting at 14:57:22
after 66 clean minutes. The old code turned each crash into "no evidence retrieved", so the questions were silently declined.
Inside one process, parallel research threads could also run the cross-encoder at the same moment; the lock below prevents that.
It cannot protect against another PROCESS using the GPU: run benchmarks alone.

`guarded(fn, ...)` runs one GPU call at a time (a process-wide lock), and on an out-of-memory error empties the CUDA cache and retries
once. A second failure is raised, so it reaches the research agent's error record and compliance ("the evidence may be incomplete")
instead of disappearing.
"""
import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()
STATS = {"calls": 0, "oom_retries": 0, "oom_failures": 0}


def _is_oom(e: BaseException) -> bool:
    s = f"{type(e).__name__} {e}".lower()
    return "out of memory" in s or "cudaerrormemoryallocation" in s


def _free_cache() -> None:
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def guarded(fn: Callable[..., Any], *args, **kwargs) -> Any:
    with _LOCK:
        STATS["calls"] += 1
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if not _is_oom(e):
                raise
            STATS["oom_retries"] += 1
            logger.warning("CUDA out of memory: freeing the cache and retrying once")
            _free_cache()
            time.sleep(0.5)
            try:
                return fn(*args, **kwargs)
            except Exception as e2:
                if _is_oom(e2):
                    STATS["oom_failures"] += 1
                raise
