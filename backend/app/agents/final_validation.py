"""Deterministic final validation: nothing reaches the user that the checker would not pass again.

Two layers, both pure Python (no model):
  1. `validate_final_claims`: the exact claims about to be shown are re-verified against the full evidence (Act, section, numbers,
     durations, judgment identity, relevance) and any claim that merely repeats an already-rejected claim is removed.
  2. `check_answer_text`: every evidence tag in the finished answer text must belong to a surviving verified claim; a tag that
     does not is removed (and, if that leaves a statement with no citation, the statement is dropped).
A removed claim is reported in `violations`, never silently. "The final answer must never contain a citation that failed
validation" is enforced here, after composition, as an independent last check.
"""
import re
from typing import List, Tuple

from app.agents.schemas import ClaimVerdict, EvidenceItem
from app.agents.verify import verify_claims

TAG = re.compile(r"\[(E\d+(?:\s*,\s*E\d+)*)\]")


def _norm(s: str) -> str:
    return " ".join((s or "").lower().split())


def validate_final_claims(verified: List[ClaimVerdict], rejected: List[ClaimVerdict], evidence: List[EvidenceItem],
                          question: str = "") -> Tuple[List[ClaimVerdict], List[str]]:
    violations: List[str] = []
    rejected_texts = {_norm(v.claim.text) for v in rejected if v.status == "rejected"}
    keep = []
    for v in verified:
        if _norm(v.claim.text) in rejected_texts:
            violations.append(f"{v.claim_id or v.claim.claim_id or 'claim'}: identical to a rejected claim; removed")
            continue
        keep.append(v)
    ok, bad = verify_claims([v.claim for v in keep], evidence, question)
    for v in bad:
        violations.append(f"{v.claim_id or v.claim.claim_id or 'claim'}: failed final re-verification ({'; '.join(v.reasons)[:160]}); removed")
    again = {id(v.claim): v for v in ok}
    ordered = [again[id(v.claim)] for v in keep if id(v.claim) in again]
    return ordered, violations


def check_answer_text(answer: str, verified: List[ClaimVerdict]) -> Tuple[str, List[str]]:
    allowed = {i for v in verified for i in (v.evidence_ids or v.claim.evidence_ids)}
    violations: List[str] = []

    def fix(m):
        ids = [i.strip() for i in m.group(1).split(",")]
        keep = [i for i in ids if i in allowed]
        if len(keep) != len(ids):
            violations.append(f"citation(s) {sorted(set(ids) - set(keep))} are not backed by a verified claim; removed")
        return f"[{', '.join(keep)}]" if keep else "\u0000"

    out_lines = []
    for line in answer.split("\n"):
        new = TAG.sub(fix, line)
        if "\u0000" in new:
            violations.append("a statement lost all its citations and was removed: " + line[:80])
            continue
        out_lines.append(new)
    return "\n".join(out_lines), violations
