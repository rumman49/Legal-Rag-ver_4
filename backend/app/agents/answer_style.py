"""Answer styles for the multi-agent workflow.

The style chosen in the chat travels with the run (chat -> runner -> orchestrator -> Scribe). The text is always built
from VERIFIED claims only: `format_answer` is the deterministic composer (also the fallback when the Scribe model's draft
fails validation), and `scribe_ok` is the check a model-written draft must pass before it replaces that composition.
Compliance notes and the disclaimer are never written by a model: they are appended by code under "Important".
"""
import re
from typing import Dict, List, Optional, Tuple

from app.agents.schemas import ClaimVerdict
from app.agents.verify import numbers

STYLES = ("short", "detailed", "long", "simple", "structured")
DISCLAIMER = "This is legal information from the retrieved sources, not legal advice."
TAG = re.compile(r"\[(E\d+(?:\s*,\s*E\d+)*)\]")
_HEAD = {"english": ("Short answer", "Details", "Important"), "hindi": ("संक्षिप्त उत्तर", "विवरण", "महत्वपूर्ण"),
         "hinglish": ("Short answer", "Details", "Important")}


def normalize_style(style: Optional[str]) -> Optional[str]:
    """None means the legacy plain bullet list (used by older callers and the 'existing system' benchmark)."""
    s = (style or "").strip().lower()
    return s if s in STYLES else None


def _tags(v: ClaimVerdict) -> str:
    return ", ".join(v.evidence_ids or v.claim.evidence_ids)


def _line(v: ClaimVerdict) -> str:
    return f"{v.claim.text.rstrip('.')}. [{_tags(v)}]"


def important_block(notes: List[str], lang: str = "english") -> str:
    h3 = _HEAD.get(lang, _HEAD["english"])[2]
    return "\n".join([f"## {h3}", *[f"- {n}" for n in notes[:6]], f"- {DISCLAIMER}"])


def format_answer(verified: List[ClaimVerdict], notes: List[str], style: Optional[str], lang: str = "english",
                  sources: str = "") -> str:
    """Deterministic styled composition. `style=None` keeps the legacy bullet list."""
    style = normalize_style(style)
    if style is None:
        lines = [f"- {_line(v)}" for v in verified] + [f"- Note: {c}" for c in notes[:3]]
        return "\n".join(lines)
    h1, h2, _ = _HEAD.get(lang, _HEAD["english"])
    if style == "structured":
        by_src: Dict[str, List[ClaimVerdict]] = {}
        for v in verified:
            by_src.setdefault(_tags(v), []).append(v)
        out = ["## Issue", _line(verified[0]) if verified else "", "", "## Rule and application"]
        for tags, group in by_src.items():
            out += [f"- ({tags}) " + " ".join(_line(g) for g in group)]
        out += ["", "## Conclusion", _line(verified[0]) if verified else "", ""]
    else:
        take = 2 if style == "short" else 1
        out = [f"## {h1}", " ".join(_line(v) for v in verified[:take]), ""]
        rest = verified[take:]
        if rest and style != "short":
            out += [f"## {h2}", *[f"- {_line(v)}" for v in rest], ""]
    if sources and style in ("long", "structured"):
        out += [sources.strip(), ""]
    out.append(important_block(notes, lang))
    return "\n".join(out)


STYLE_BRIEF = {
    "short": "Write 2 or 3 sentences in total. No headings except the ones shown.",
    "detailed": "One-sentence short answer, then a bullet list covering every verified statement.",
    "long": "A fuller explanation: a short answer, then one paragraph per verified statement in a sensible order.",
    "simple": "Use very plain English a non-lawyer understands, short sentences, no jargon. Keep section numbers exact.",
    "structured": "Use the headings Issue, Rule and application, Conclusion.",
}


def scribe_user_prompt(question: str, verified: List[ClaimVerdict], style: str) -> str:
    stm = "\n".join(f"{i}. {v.claim.text.rstrip('.')}. [{_tags(v)}]" for i, v in enumerate(verified, 1))
    return (f"Question: {question}\n\nVERIFIED STATEMENTS (the only facts you may use):\n{stm}\n\n"
            f"Style: {style}. {STYLE_BRIEF.get(style, STYLE_BRIEF['detailed'])}\n"
            "Write ONLY the answer body in Markdown starting with the heading '## Short answer'; add '## Details' only when "
            "the style needs it AND there is more than one statement (never repeat a sentence). Copy each statement's [E#] tag next to the words that rely on it. Do not add facts, numbers, "
            "sections, cases or advice. Do not write an 'Important' section or a disclaimer: the system adds them.")


def scribe_ok(text: str, verified: List[ClaimVerdict], notes: List[str], style: Optional[str] = None) -> Tuple[bool, str]:
    """Deterministic gate for a model-written draft. Returns (accepted, reason)."""
    t = (text or "").strip()
    if not t:
        return False, "empty draft"
    allowed = {i for v in verified for i in (v.evidence_ids or v.claim.evidence_ids)}
    used = {i.strip() for m in TAG.findall(t) for i in m.split(",")}
    if not used:
        return False, "no evidence tags"
    if used - allowed:
        return False, f"unknown evidence tags {sorted(used - allowed)}"
    missing = allowed - used
    if missing:
        return False, f"dropped evidence tags {sorted(missing)}"
    src = " ".join(v.claim.text for v in verified)
    n_out, n_src = numbers(TAG.sub("", t)), numbers(src)
    if n_out - n_src:
        return False, f"numbers not in the verified statements: {sorted(n_out - n_src)[:5]}"
    if n_src - n_out:
        return False, f"verified numbers missing from the draft: {sorted(n_src - n_out)[:5]}"
    heads = [h.strip().lower() for h in re.findall(r"(?m)^\s*##\s*(.+?)\s*$", t)]
    want = {"short": ["short answer"], "detailed": ["short answer", "details"], "long": ["short answer", "details"],
            "structured": ["issue", "rule and application", "conclusion"]}.get(style or "")
    if want:
        if not heads or heads[0] != want[0] or any(h not in want for h in heads) or len(set(heads)) != len(heads):
            return False, f"headings {heads} do not match the {style} layout"
        if not t.lstrip().startswith("##"):
            return False, "text before the first heading"
        for blk in re.split(r"(?m)^\s*##.*$", t)[1:]:
            if not blk.strip():
                return False, "a heading with no content"
    sents = [" ".join(x.lower().split()) for x in re.split(r"(?<=[.!?])\s+|\n+", TAG.sub("", t)) if len(x.split()) > 6]
    if len(sents) != len(set(sents)):
        return False, "repeats the same sentence"
    if re.search(r"(?im)^\s*#+\s*(important|disclaimer)", t):
        return False, "wrote its own Important section"
    if len(t) > 3 * len(src) + 400:
        return False, "far longer than the verified statements"
    return True, ""
