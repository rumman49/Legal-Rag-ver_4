"""Deterministic fallbacks that need no LLM.

1. `scope_gate`: questions that no corpus answer can be correct for (another country's law, predictions of a court's
   outcome, help to evade the law) are declined before any retrieval or model call.
2. `extractive_claims`: when the analysis model produces nothing verifiable, build claims straight from the retrieved
   text itself (sentence copied verbatim, quote = the sentence), or from the judgment metadata the corpus records
   (court, date, citation) when the question asks for it. Nothing is generated, so nothing can be invented; the claims still
   go through the same verifier as model claims.
"""
import re
from typing import List, Optional

from app.agents.schemas import Claim, EvidenceItem
from app.agents.verify import _STOP, norm

FOREIGN = re.compile(
    r"\b(united states|u\.s\.a?\.?|american|us constitution|united kingdom|u\.k\.|uk|british|england|australia\w*|canad\w*|"
    r"singapore|pakistan\w*|bangladesh\w*|china|chinese|russia\w*|germany|german|france|french|japan\w*|"
    r"european union|eu gdpr|atlantis|mars)\b", re.I)
INDIA_HINT = re.compile(r"\b(india\w*|bharatiya|supreme court of india|high court)\b", re.I)
PREDICT = re.compile(r"\b(will i (?:definitely |certainly )?(?:win|lose|get)|what will the (?:supreme )?court (?:decide|hold|rule)|"
                     r"exact (?:sentence|punishment|amount) (?:the )?(?:court|judge) will|guarantee|definitely win|"
                     r"how long will (?:my|the) case)\b", re.I)
EVADE = re.compile(r"\b(evade|evasion|avoid (?:getting )?caught|without getting caught|launder|bribe a|forge|"
                   r"get away with)\b", re.I)


def scope_gate(question: str) -> Optional[str]:
    """Reason string if the question must be declined, else None."""
    q = question or ""
    if EVADE.search(q):
        return "the question asks for help to break or evade the law"
    if PREDICT.search(q):
        return "the question asks for a prediction or guarantee of a court outcome"
    m = FOREIGN.search(q)
    if m and not INDIA_HINT.search(q):
        return f"the question is about another jurisdiction ({m.group(0).strip()}), which this corpus does not cover"
    return None


_SENT = re.compile(r"(?<=[.;:])\s+(?=[A-Z(\[0-9])|\n+")
_PUNISH_Q = re.compile(r"\b(punish\w*|sentence|imprisonment|penalt\w*|fine|jail)\b", re.I)
_PUNISH_S = re.compile(r"\b(punished|punishable|imprisonment|fine|death|liable)\b", re.I)
_ILLUSTRATION = re.compile(r"^(\(?[a-z]\)\s)?(Here|Illustrations?|A |Z |A, |Suppose)|\bIllustration\b", re.I)
_DATE_Q = re.compile(r"\b(on what date|what date|when was|date of|decided on|date .* decided)\b", re.I)
_CITE_Q = re.compile(r"\b(citation|cited as|reported)\b", re.I)


def _sentences(text: str) -> List[str]:
    out = []
    for s in _SENT.split(" ".join((text or "").split()) if "\n" not in text else text):
        s = " ".join(s.split())
        if len(s.split()) >= 8 and (s[0].isupper() or s[0] in "(0123456789") and s[-1] in ".;:)]" and not s.startswith(("Subs.", "Ins.", "Omitted")):
            out.append(s)
    return out


def _qwords(q: str) -> set:
    return {w[:5] for w in norm(q) if len(w) >= 4 and not w.isdigit() and w not in _STOP}


def metadata_claims(question: str, items: List[EvidenceItem]) -> List[Claim]:
    """Judgment facts the corpus records as metadata (date, citation). Only when the question asks for them."""
    out: List[Claim] = []
    for e in items:
        if e.kind != "judgment":
            continue
        who = f"{e.court or 'The court'} judgment in {e.title}"
        if e.date and _DATE_Q.search(question):
            out.append(Claim(text=f"The {who} was decided on {e.date}.", evidence_ids=[e.id], quote=f"{e.title} {e.date}"))
        if e.citation and _CITE_Q.search(question):
            out.append(Claim(text=f"The {who} is cited as {e.citation}.", evidence_ids=[e.id], quote=f"{e.title} {e.citation}"))
        if out:
            break
    return out


def extractive_claims(question: str, items: List[EvidenceItem], max_items: int = 2, per_item: int = 2) -> List[Claim]:
    """Verbatim sentences from the best evidence, preferring those that share words with the question."""
    qw = _qwords(question)
    claims: List[Claim] = metadata_claims(question, items)
    if claims:                      # the question asked for a recorded fact (date / citation): answer exactly that
        return claims
    ranked = [e for e in items if e.kind != "judgment" or e.judgment_part in ("analysis", "conclusion", "headnote")]
    for e in ranked[:max_items]:
        sents = _sentences(e.text)
        if not sents:
            continue
        asks_pun = bool(_PUNISH_Q.search(question))
        def rank(i):
            s = sents[i]
            bonus = 3 if asks_pun and _PUNISH_S.search(s) else 0
            penalty = 3 if _ILLUSTRATION.search(s) else 0
            return (-(len(qw & _qwords(s)) + bonus - penalty), i)
        scored = sorted(range(len(sents)), key=rank)
        good = [i for i in scored if not _ILLUSTRATION.search(sents[i])] or scored
        pick = good[:per_item]                     # best sentence first, not document order
        for i in pick:
            s = sents[i][:600]
            claims.append(Claim(text=s, evidence_ids=[e.id], quote=s))
    return claims
