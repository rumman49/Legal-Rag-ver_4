"""Dedicated Chroma collections per legal document kind, migrated from the original `chunks` collection.

The original collection is never modified. The split collections hold the same ids, vectors and metadata (no text,
like the original); text still comes from CorpusStore. Agents query their own collection and fall back to the
others (and the original) when the preferred one under-delivers.
"""
import re
from typing import Dict, List, Optional, Tuple

LEGISLATION, REGULATIONS, JUDGMENTS, OTHER = "legal_legislation", "legal_regulations", "legal_judgments", "legal_other"
SPLIT = (LEGISLATION, REGULATIONS, JUDGMENTS, OTHER)
AGENT_COLLECTIONS = {"legislation_research": (LEGISLATION,), "rules_research": (REGULATIONS,),
                     "case_law_research": (JUDGMENTS,)}

_RULE_TYPES = {"rule", "rules", "regulation", "regulations", "notification", "circular", "order", "schedule",
               "form", "scheme", "direction", "directions", "bye-law", "bylaw"}
_ACT_TYPES = {"act", "amendment_act", "repeal_act", "constitution", "statute", "ordinance"}
_SUBORDINATE_TITLE = re.compile(r"\b(Rules|Regulations|Bye-?laws|Scheme|Directions|Orders?)\s*,?\s*(\d{4})?\s*$", re.I)
_JUDGMENT_TITLE = re.compile(r"\b(v\.?|vs\.?|versus)\b|\bjudgment\b|\bcriminal appeal\b|\bcivil appeal\b", re.I)


def classify(meta: Dict) -> Tuple[str, str]:
    """(collection, reason). Uncertain documents go to legal_other."""
    dt = str(meta.get("document_type") or "").strip().lower()
    title = str(meta.get("act_title") or meta.get("act_name") or "").strip()
    if dt in ("judgment", "judgement", "case", "order_of_court"):
        return JUDGMENTS, f"document_type={dt}"
    if dt in _RULE_TYPES:
        return REGULATIONS, f"document_type={dt}"
    if not title or len(title) < 3:
        return OTHER, "no title"
    if dt in _ACT_TYPES:
        # Primary legislation, except a title that is clearly subordinate ("... Rules, 1995").
        if _SUBORDINATE_TITLE.search(title) and not re.search(r"\bAct\b", title, re.I):
            return REGULATIONS, "title is subordinate legislation"
        return LEGISLATION, f"document_type={dt}"
    if _JUDGMENT_TITLE.search(title) and not re.search(r"\bAct\b", title, re.I):
        return OTHER, "looks like a case title but type unknown"
    return OTHER, f"unknown document_type={dt or 'missing'}"


def _client():
    from app.rag.chroma_manager import get_vectorstore
    return get_vectorstore()._client


def existing_counts() -> Dict[str, int]:
    try:
        return {c.name: c.count() for c in _client().list_collections()}
    except Exception:
        return {}


_ready: Optional[bool] = None


def marker_path():
    from app.core.config import settings
    return settings.chroma_persist_path / "split_ready.json"


def split_ready(refresh: bool = False) -> bool:
    """True only once the migration finished AND verified (marker written by scripts/migrate_collections.py),
    so a half-copied split is never queried."""
    global _ready
    if _ready is None or refresh:
        try:
            _ready = marker_path().exists() and existing_counts().get(LEGISLATION, 0) > 0
        except Exception:
            _ready = False
    return bool(_ready)


def get_collection(name: str):
    return _client().get_collection(name)
