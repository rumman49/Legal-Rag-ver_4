"""Metadata filters parsed from a question with regex, and a predicate that applies them to chunks.

Matching is deliberately lenient so filters never empty the results by accident:
- A chunk that has no value for a field passes that field's check (older corpora lack these fields).
- A state filter also admits Central laws, which apply in every state.
- Repealed / spent laws are excluded unless the question asks about repeal, history or old law.
"""
import re
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Set

from app.corpus_build.metadata import STATE_ALIASES, STATES

_STATE_RE = re.compile(r"\b(" + "|".join(re.escape(s) for s in sorted(STATES, key=len, reverse=True)) + r")\b", re.I)
# Short aliases only when written as a token on their own ("UP", "MP", "TN"), never inside words.
_ALIAS_RE = re.compile(r"(?<![\w.])(" + "|".join(re.escape(a) for a in sorted(
    (a for a in STATE_ALIASES if len(a) > 3 or "." in a or "&" in a), key=len, reverse=True)) + r")(?![\w])", re.I)
_SHORT_ALIAS_RE = re.compile(r"\b(UP|MP|TN|AP|WB|HP|J&K)\b")   # case-sensitive: "up"/"ap" are English words

TYPE_WORDS = [
    ("judgment", r"\b(?:judge?ments?|case\s*laws?|precedents?|rulings?|verdicts?|decided\s+cases?|"
                 r"supreme\s+court\s+(?:held|said|ruled)|high\s+court\s+(?:held|said|ruled)|landmark\s+cases?)\b"),
    ("notification", r"\bnotifications?\b|\bgazette\b|\bG\.?S\.?R\.?\b|\bS\.O\.\s*\d"),
    ("circular", r"\bcirculars?\b|\boffice\s+memorand(?:um|a)\b"),
    ("rule", r"\brules\b(?!\s+of\s+(?:law|evidence|natural))"),
    ("regulation", r"\bregulations\b"),
    ("ordinance", r"\bordinances?\b"),
    ("order", r"\bgovernment\s+orders?\b|\bG\.O\.\b"),
    ("constitution", r"\bconstitution(?:al)?\b|\barticle\s+\d+"),
    ("form", r"\bforms?\s+(?:no\.?|for|under)\b"),
]
STATUTE_TYPES = {"act", "amendment_act", "repeal_act", "ordinance", "constitution", "rule", "regulation", "statute"}
DELEGATED_TYPES = {"rule", "regulation", "notification", "circular", "order", "schedule", "form"}

YEAR_AFTER_RE = re.compile(r"\b(?:after|since|post|from)\s+(1[89]\d{2}|20\d{2})\b", re.I)
YEAR_BEFORE_RE = re.compile(r"\b(?:before|prior\s+to|pre|until|till|up\s*to)\s+(1[89]\d{2}|20\d{2})\b", re.I)
YEAR_RANGE_RE = re.compile(r"\b(?:between|from)\s+(1[89]\d{2}|20\d{2})\s+(?:and|to|-)\s+(1[89]\d{2}|20\d{2})\b", re.I)
YEAR_IN_RE = re.compile(r"\b(?:in|of|during|year)\s+(1[89]\d{2}|20\d{2})\b", re.I)
LAST_N_RE = re.compile(r"\b(?:last|past|recent)\s+(\d{1,2})\s+years?\b", re.I)
REPEAL_RE = re.compile(r"\b(?:repeal(?:ed)?|spent|old\s+law|historical|history|earlier\s+law|no\s+longer\s+in\s+force)\b", re.I)
# Phrases match in any case; the abbreviations only in capitals ("sc"/"hc" are not words to guess on).
SC_RE = re.compile(r"(?i:\bsupreme\s+court\b|\bapex\s+court\b)|\bSC\b")
HC_RE = re.compile(r"(?i:\bhigh\s+courts?\b)|\bHC\b")
TRIBUNAL_RE = re.compile(r"\btribunal\b|\bNCLT\b|\bNCLAT\b|\bNGT\b|\bITAT\b|\bCESTAT\b|\bconsumer\s+commission\b", re.I)


@dataclass
class QueryFilters:
    jurisdictions: Set[str] = field(default_factory=set)
    document_types: Set[str] = field(default_factory=set)
    year_from: Optional[int] = None
    year_to: Optional[int] = None
    court_levels: Set[str] = field(default_factory=set)
    include_repealed: bool = False
    act_needle: Optional[str] = None         # substring of act_name / parent_act
    statute_only: bool = False               # exclude judgments
    strict_types: bool = False               # document_types chosen deliberately (agent tools): no leniency
    explicit: Set[str] = field(default_factory=set)   # which filters the user actually stated
    collections: tuple = ()                  # preferred split Chroma collections (agent retrieval); () = original

    def is_empty(self) -> bool:
        return not (self.jurisdictions or self.document_types or self.year_from or self.year_to
                    or self.court_levels or self.act_needle or self.statute_only)

    def as_dict(self) -> Dict:
        d = asdict(self)
        return {k: (sorted(v) if isinstance(v, set) else v) for k, v in d.items() if v not in (None, set(), False, "", ())}


def parse_filters(query: str, current_year: int = 2026) -> QueryFilters:
    f = QueryFilters()
    q = query or ""
    for m in _STATE_RE.finditer(q):
        f.jurisdictions.add(next(s for s in STATES if s.lower() == m.group(1).lower()))
    for m in _ALIAS_RE.finditer(q):
        st = STATE_ALIASES.get(m.group(1).lower())
        # City names ("Lucknow bench", "Bombay High Court") only signal a state in a court context.
        if st and (len(m.group(1)) > 6 or HC_RE.search(q) or m.group(1).lower() in ("orissa", "pondicherry", "uttaranchal")):
            f.jurisdictions.add(st)
    for m in _SHORT_ALIAS_RE.finditer(q):
        f.jurisdictions.add(STATE_ALIASES[m.group(1).lower()])
    if f.jurisdictions:
        f.explicit.add("jurisdiction")
    if re.search(r"\b(?:central\s+(?:act|law|govt|government)|parliament)\b", q, re.I):
        f.jurisdictions.add("Central")

    for dtype, pat in TYPE_WORDS:
        if re.search(pat, q, re.I):
            f.document_types.add(dtype)
    if f.document_types:
        f.explicit.add("document_type")

    if SC_RE.search(q):
        f.court_levels.add("supreme_court")
    if HC_RE.search(q):
        f.court_levels.add("high_court")
    if TRIBUNAL_RE.search(q):
        f.court_levels.add("tribunal")
    if f.court_levels and "judgment" not in f.document_types and re.search(r"\b(?:held|ruled|decided|said|judg|case|verdict)", q, re.I):
        f.document_types.add("judgment")

    m = YEAR_RANGE_RE.search(q)
    if m:
        f.year_from, f.year_to = sorted((int(m.group(1)), int(m.group(2))))
    else:
        a, b = YEAR_AFTER_RE.search(q), YEAR_BEFORE_RE.search(q)
        if a:
            f.year_from = int(a.group(1))
        if b:
            f.year_to = int(b.group(1))
        n = LAST_N_RE.search(q)
        if n:
            f.year_from = current_year - int(n.group(1))
        # "judgments in 2019" / "notifications in 2019" is a year filter; "Companies Act, 2013" is a title.
        y = YEAR_IN_RE.search(q)
        dated = {"judgment", "notification", "circular", "order"}
        if y and not (a or b or n) and f.document_types & dated:
            f.year_from = f.year_to = int(y.group(1))
    if f.year_from or f.year_to:
        f.explicit.add("year")
    # The IPC, CrPC and Evidence Act are stored as repealed: naming one asks for that law, so do not filter it out.
    from app.rag.legal_refs import strong_acts
    f.include_repealed = bool(REPEAL_RE.search(q)) or any(a.code in ("IPC", "CRPC", "IEA") for a in strong_acts(q))
    return f


def _year_of(meta: Dict) -> Optional[int]:
    for k in ("decision_year", "act_year"):
        v = meta.get(k)
        if isinstance(v, int):
            return v
        if isinstance(v, str) and v[:4].isdigit():
            return int(v[:4])
    d = meta.get("issued_date") or meta.get("decision_date")
    return int(d[:4]) if isinstance(d, str) and d[:4].isdigit() else None


def make_predicate(f: Optional[QueryFilters]) -> Optional[Callable[[Dict], bool]]:
    """Returns a metadata -> bool predicate, or None when nothing needs filtering."""
    if f is None:
        return None
    juris = set(f.jurisdictions) | ({"Central"} if f.jurisdictions else set())
    types = set(f.document_types)
    needle = (f.act_needle or "").lower()

    def ok(meta: Dict) -> bool:
        j = meta.get("jurisdiction")
        if juris and j and j not in juris:
            return False
        t = meta.get("document_type")
        if t and types and t not in types:
            # Parsed from a question: "rules under the X Act" should still reach the Act itself, so only
            # judgments vs statutes is strict. Chosen by an agent tool: exact.
            if f.strict_types or not ((types & STATUTE_TYPES or types & DELEGATED_TYPES)
                                      and t in STATUTE_TYPES | DELEGATED_TYPES):
                return False
        if f.statute_only and t == "judgment":
            return False
        lv = meta.get("court_level")
        if f.court_levels and lv and lv not in f.court_levels:
            return False
        if f.year_from or f.year_to:
            y = _year_of(meta)
            if y and ((f.year_from and y < f.year_from) or (f.year_to and y > f.year_to)):
                return False
        if not f.include_repealed and meta.get("status") in ("repealed", "spent", "superseded"):
            return False
        if needle:
            hay = f"{meta.get('act_name', '')} {meta.get('parent_act', '')} {meta.get('case_title', '')}".lower()
            if needle not in hay:
                return False
        return True

    if f.is_empty() and f.include_repealed:
        return None
    return ok


def merge(base: QueryFilters, **overrides) -> QueryFilters:
    """Copy of `base` with agent/tool supplied values applied (None/empty values are ignored)."""
    f = QueryFilters(**{k: (set(v) if isinstance(v, set) else v) for k, v in asdict(base).items()})
    for k, v in overrides.items():
        if v in (None, "", [], set()):
            continue
        if k in ("jurisdictions", "document_types", "court_levels"):
            v = {v} if isinstance(v, str) else set(v)
            if k == "jurisdictions":
                from app.corpus_build.metadata import canonical_state
                v = {canonical_state(x) or x for x in v}
        setattr(f, k, v)
    return f


def describe(f: QueryFilters) -> List[str]:
    d = f.as_dict()
    d.pop("explicit", None)
    return [f"{k}={v}" for k, v in d.items()]
