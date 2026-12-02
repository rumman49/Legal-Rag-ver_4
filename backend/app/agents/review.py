"""Human-lawyer review queue. Approval is recorded only from an authenticated human API call; no LLM is ever
asked to approve, and a review task is never closed automatically."""
import time
import uuid
from typing import Any, Dict, List, Optional

from app.agents.schemas import ReviewTask
from app.agents.store import log_event, read_json, update_json

FILE = "reviews.json"


def create_review(run_id: str, question: str, draft: str, reasons: List[str], claims: List[Dict[str, Any]],
                  evidence: List[Dict[str, Any]], languages: List[str]) -> ReviewTask:
    t = ReviewTask(id="rv-" + uuid.uuid4().hex[:8], run_id=run_id, question=question, draft_answer=draft, reasons=reasons,
                   claims=claims, evidence=evidence, languages=languages, created_at=time.time())
    update_json(FILE, {}, lambda d: (d.__setitem__(t.id, t.model_dump()) or d))
    log_event({"agent": "human_review", "run_id": run_id, "status": "queued", "review_id": t.id})
    return t


def list_reviews(status: Optional[str] = None) -> List[ReviewTask]:
    tasks = [ReviewTask(**v) for v in read_json(FILE, {}).values()]
    tasks = [t for t in tasks if not status or t.status == status]
    return sorted(tasks, key=lambda t: -t.created_at)


def get_review(rid: str) -> ReviewTask:
    d = read_json(FILE, {}).get(rid)
    if not d:
        raise KeyError(rid)
    return ReviewTask(**d)


def decide(rid: str, reviewer: str, decision: str, notes: str = "", edited_answer: str = "") -> ReviewTask:
    """decision: approve | reject | edit. The reviewer must identify themselves."""
    if len(reviewer.strip()) < 3:
        raise ValueError("reviewer name is required")
    if decision not in ("approve", "reject", "edit"):
        raise ValueError("decision must be approve, reject or edit")
    t = get_review(rid)
    if t.status != "pending":
        raise ValueError(f"review already {t.status}")
    if decision == "edit" and not edited_answer.strip():
        raise ValueError("edited_answer is required for an edit")
    t.status = {"approve": "approved", "reject": "rejected", "edit": "edited"}[decision]
    t.reviewer, t.notes, t.decided_at = reviewer.strip(), notes[:2000], time.time()
    t.final_answer = (edited_answer.strip() if decision == "edit" else t.draft_answer if decision == "approve" else "")
    update_json(FILE, {}, lambda d: (d.__setitem__(t.id, t.model_dump()) or d))
    log_event({"agent": "human_review", "run_id": t.run_id, "status": t.status, "review_id": t.id, "reviewer": t.reviewer})
    return t


def attach_explanations(rid: str, explanations: Dict[str, str]) -> None:
    def fn(d):
        if rid in d:
            d[rid]["simple_explanation"] = explanations
        return d
    update_json(FILE, {}, fn)
