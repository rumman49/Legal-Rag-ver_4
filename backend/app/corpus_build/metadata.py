"""Regex metadata extraction, per document type.

Every field here is filterable at query time (see app/rag/query_filters.py), so values are normalized:
document_type is one of DOC_TYPES, jurisdiction is a canonical state/UT name or "Central", dates are
ISO (YYYY-MM-DD), years are ints, and list fields are "; "-joined strings (Chroma metadata is scalar).
"""
import re
from datetime import date
from typing import Dict, List, Optional, Tuple

DOC_TYPES = (
    "constitution", "act", "amendment_act", "repeal_act", "ordinance", "rule", "regulation", "statute",
    "notification", "circular", "order", "schedule", "form", "appendix", "judgment", "document",
)

# India Code "Type:" header / folder name -> (document_type, status)
INDIACODE_TYPES = {
    "acts": ("act", "in_force"),
    "act amendments": ("amendment_act", "in_force"),
    "acts not enforced": ("act", "not_enforced"),
    "spent acts": ("act", "spent"),
    "repeal acts": ("repeal_act", "in_force"),
    "constitution of india": ("constitution", "in_force"),
    "central ordinance": ("ordinance", "in_force"),
    "ordinance": ("ordinance", "in_force"),
    "rule": ("rule", "in_force"),
    "regulation": ("regulation", "in_force"),
    "regulation under article 240": ("regulation", "in_force"),
    "statute": ("statute", "in_force"),
    "notification": ("notification", "in_force"),
    "circular": ("circular", "in_force"),
    "order": ("order", "in_force"),
    "schedule": ("schedule", "in_force"),
    "form": ("form", "in_force"),
    "appendix": ("appendix", "in_force"),
}

# Delegated legislation: India Code's Year / Act number describe the PARENT act, not the document.
DELEGATED = {"rule", "regulation", "notification", "circular", "order", "schedule", "form", "appendix", "statute"}

STATES = [
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh",
    "Chhattisgarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep",
    "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry",
    "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
    "West Bengal",
]
STATE_ALIASES = {
    "up": "Uttar Pradesh", "u.p.": "Uttar Pradesh", "mp": "Madhya Pradesh", "m.p.": "Madhya Pradesh",
    "tn": "Tamil Nadu", "ap": "Andhra Pradesh", "a.p.": "Andhra Pradesh", "wb": "West Bengal",
    "hp": "Himachal Pradesh", "h.p.": "Himachal Pradesh", "j&k": "Jammu and Kashmir", "j & k": "Jammu and Kashmir",
    "orissa": "Odisha", "pondicherry": "Puducherry", "uttaranchal": "Uttarakhand", "bombay": "Maharashtra",
    "madras": "Tamil Nadu", "calcutta": "West Bengal", "nct of delhi": "Delhi", "new delhi": "Delhi",
    "mysore": "Karnataka", "allahabad": "Uttar Pradesh", "lucknow": "Uttar Pradesh",
    "gauhati": "Assam", "guwahati": "Assam", "patna": "Bihar", "cuttack": "Odisha", "nagpur": "Maharashtra",
    "aurangabad": "Maharashtra", "jabalpur": "Madhya Pradesh", "indore": "Madhya Pradesh",
    "gwalior": "Madhya Pradesh", "jodhpur": "Rajasthan", "jaipur": "Rajasthan", "ernakulam": "Kerala",
    "dharwad": "Karnataka", "kalaburagi": "Karnataka", "srinagar": "Jammu and Kashmir", "ranchi": "Jharkhand",
    "bilaspur": "Chhattisgarh", "shimla": "Himachal Pradesh", "nainital": "Uttarakhand", "amaravati": "Andhra Pradesh",
    "hyderabad": "Telangana", "chennai": "Tamil Nadu", "madurai": "Tamil Nadu", "kolkata": "West Bengal",
    "panaji": "Goa", "gangtok": "Sikkim", "agartala": "Tripura", "imphal": "Manipur", "shillong": "Meghalaya",
    "kohima": "Nagaland", "aizawl": "Mizoram", "itanagar": "Arunachal Pradesh", "chandigarh": "Punjab",
}
_STATE_RE = re.compile(r"\b(" + "|".join(re.escape(s) for s in sorted(STATES, key=len, reverse=True)) + r")\b",
                       re.IGNORECASE)

MONTHS = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS["sept"] = 9

# ---- generic patterns ----------------------------------------------------------------------------

YEAR_RE = re.compile(r"\b(1[789]\d{2}|20\d{2})\b")
DATE_TEXT_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:day\s+of\s+)?([A-Za-z]{3,9})\.?,?\s*(1[89]\d{2}|20\d{2})\b")
DATE_NUM_RE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](1[89]\d{2}|20\d{2})\b")
MONTH_FIRST_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s*(1[89]\d{2}|20\d{2})\b")
# ISO / year-first: 2024-11-08, 2024/11/08, 2024-11-08T10:00:00Z (JSON datasets give dates this way)
ISO_DATE_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})[-/](\d{1,2})[-/](\d{1,2})(?=\b|T)")


MAX_YEAR = date.today().year + 1   # Vikram Samvat years (2079, ...) and OCR noise are not Gregorian dates


def to_iso(d: int, m: int, y: int) -> Optional[str]:
    if not 1800 <= y <= MAX_YEAR:
        return None
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_date(text: str) -> Optional[str]:
    """First recognisable date in text -> ISO string."""
    best: List[Tuple[int, str]] = []
    for m in DATE_TEXT_RE.finditer(text):
        mon = MONTHS.get(m.group(2).lower().rstrip("."))
        iso = mon and to_iso(int(m.group(1)), mon, int(m.group(3)))
        if iso:
            best.append((m.start(), iso))
    for m in MONTH_FIRST_RE.finditer(text):
        mon = MONTHS.get(m.group(1).lower())
        iso = mon and to_iso(int(m.group(2)), mon, int(m.group(3)))
        if iso:
            best.append((m.start(), iso))
    for m in DATE_NUM_RE.finditer(text):
        iso = to_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            best.append((m.start(), iso))
    for m in ISO_DATE_RE.finditer(text):
        iso = to_iso(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if iso:
            best.append((m.start(), iso))
    return min(best)[1] if best else None


def canonical_state(name: str) -> Optional[str]:
    if not name:
        return None
    n = name.strip().lower()
    if n in ("central", "india", "union", "union of india", "centre", "center"):
        return "Central"
    if n in STATE_ALIASES:
        return STATE_ALIASES[n]
    m = _STATE_RE.search(name)
    return next((s for s in STATES if s.lower() == m.group(1).lower()), None) if m else None


def join(values) -> Optional[str]:
    seen = []
    for v in values:
        v = re.sub(r"\s+", " ", str(v)).strip(" ,;.")
        if v and v not in seen:
            seen.append(v)
    return "; ".join(seen) if seen else None


# ---- India Code markdown header ----------------------------------------------------------------

HEADER_FIELD_RE = re.compile(r"^- \*\*([A-Za-z ]+):\*\*\s*(.*)$", re.MULTILINE)


def parse_indiacode_header(md: str) -> Tuple[Dict, str]:
    """Splits an india-code-en .md into (header fields, body). Body starts after the first '---' line."""
    meta: Dict = {}
    title_m = re.match(r"\s*#\s+(.+)", md)
    if title_m:
        meta["title"] = title_m.group(1).strip()
    parts = re.split(r"(?m)^---\s*$", md, maxsplit=1)
    head, body = (parts[0], parts[1]) if len(parts) == 2 else ("", md)
    for k, v in HEADER_FIELD_RE.findall(head):
        meta[k.strip().lower().replace(" ", "_")] = v.strip()
    lt = re.search(r"(?m)^>\s*(.+)$", head)
    if lt:
        meta["long_title"] = lt.group(1).strip()
    return meta, body.lstrip("\n")


def indiacode_fields(h: Dict) -> Dict:
    """Maps header fields to canonical metadata, putting delegated-legislation year/act no. on the parent."""
    doc_type, status = INDIACODE_TYPES.get((h.get("type") or "").strip().lower(), ("document", "unknown"))
    out = {
        "title": h.get("title"),
        "document_type": doc_type,
        "status": status,
        "jurisdiction": canonical_state(h.get("jurisdiction") or ""),
        "department": h.get("department"),
        "source_url": h.get("source"),
        "long_title": h.get("long_title"),
        "collection": h.get("type"),
    }
    rep = (h.get("repealed") or "").strip().lower()
    if rep in ("yes", "true", "1"):
        out["status"] = "repealed"
    year = int(h["year"]) if (h.get("year") or "").isdigit() else None
    act_no = h.get("act_number")
    if doc_type in DELEGATED:
        out["parent_act_year"], out["parent_act_number"] = year, act_no
    else:
        out["act_year"], out["act_number"] = year, act_no
    return out


# ---- statutes ------------------------------------------------------------------------------------

ACT_NO_RE = re.compile(r"\bACT\s+No\.?\s*([0-9IVXLC]+)\s+OF\s+(\d{4})", re.IGNORECASE)
ENACTED_RE = re.compile(r"\[\s*(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+,?\s*\d{4})\s*\.?\s*\]")
LONG_TITLE_RE = re.compile(r"(?m)^\s*(An\s+Act\s+(?:to|further\s+to|for|relating)\b[^\n]{10,800}?(?:thereto|therewith|purposes?|matters?)?\.)\s*$")
TITLE_YEAR_RE = re.compile(r"\b(1[789]\d{2}|20\d{2})\b")
ACT_TITLE_YEAR_RE = re.compile(r"\b(?:Act|Code|Ordinance|Sanhita|Adhiniyam|Regulation|Order)\b[,.]?\s*"
                               r"(1[789]\d{2}|20\d{2})\b", re.I)
SHORT_TITLE_RE = re.compile(r"may\s+be\s+called\s+the\s+(.{5,200}?(?:Act|Code|Rules|Regulations|Order|Scheme|Sanhita|Adhiniyam),?\s*(?:\d{4})?)",
                            re.IGNORECASE)
REPEALED_RE = re.compile(r"\b(?:hereby\s+repealed|stands\s+repealed|is\s+repealed)\b", re.IGNORECASE)


def statute_fields(text: str) -> Dict:
    head = text[:6000]
    out: Dict = {}
    m = ACT_NO_RE.search(head)
    if m:
        # "ACT NO. 2 OF 2016" is the number's year, which can differ from the act's own year (JJ Act, 2015).
        out["act_number"] = f"{m.group(1)} of {m.group(2)}"
    m = LONG_TITLE_RE.search(head)
    if m:
        out["long_title"] = re.sub(r"\s+", " ", m.group(1)).strip()
    m = ENACTED_RE.search(head)
    if m:
        out["enacted_date"] = parse_date(m.group(1))
    m = SHORT_TITLE_RE.search(text[:20000])
    if m:
        out["short_title"] = re.sub(r"\s+", " ", m.group(1)).strip(" ,.")
    return out


# ---- delegated legislation: notifications, rules, circulars, orders --------------------------------

GAZETTE_NO_RE = re.compile(r"\b((?:G\.?\s?S\.?\s?R|S\.?\s?O|S\.?\s?R\.?\s?O)\.?\s*\d+\s*\(\s*E\s*\))", re.IGNORECASE)
# A line that is just "No. 02/2019-Central Excise (NT)"; "No. 759] NEW DELHI, ..." is the gazette issue no.
NOTIF_LINE_RE = re.compile(r"(?m)^\s*(?:[Nn]otification\s+)?No\.\s*([A-Z0-9][^\n\]]{1,80}?)\s*$")
NOTIF_NO_RE = re.compile(r"(?<!F\.)(?<!F\. )(?<!File )(?<!F)\bNo\.?\s*([A-Z0-9][\w./()\-–]{2,60}?)"
                         r"(?=\s*(?:,|;|\s+dated|\s+Dated|\s*$|\s+[A-Z][a-z]))", re.MULTILINE)
CIRCULAR_NO_RE = re.compile(r"\bCircular\s+No\.?\s*:?\s*([\w./\-–() ]{1,40}?)(?=\s*(?:,|dated|Dated|\n|$))", re.IGNORECASE)
FILE_NO_RE = re.compile(r"\b(?:F\.?\s?No\.?|File\s+No\.?)\s*([\w./\-–()]*\d[\w./\-–()]{2,60})", re.IGNORECASE)
SUBJECT_RE = re.compile(r"\b(?:Subject\s*[:.\-–—]+|Sub\s*:\s*-?)\s*(.{5,250}?)(?:\.\s|\n|$)", re.IGNORECASE)
PLACE_DATE_RE = re.compile(r"(?m)^\s*(?:New Delhi|[A-Z][a-z]+(?:\s[A-Z][a-z]+)?),?\s+(?:the\s+)?(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+,?\s*\d{4})")
DATED_RE = re.compile(r"\b[Dd]ated\s*[:\-]?\s*(\d{1,2}(?:st|nd|rd|th)?[\s./-]+[A-Za-z0-9]+[\s.,/-]+\d{4})")
MINISTRY_RE = re.compile(r"(?m)^\s*(MINISTRY\s+OF\s+[A-Z ,&]+|GOVERNMENT\s+OF\s+[A-Z ]+|DEPARTMENT\s+OF\s+[A-Z ,&]+)\s*$")
POWERS_RE = re.compile(
    r"in\s+exercise\s+of\s+the\s+powers?\s+conferred\s+(?:by|under|upon\s+it\s+by)\s+(.{0,400}?)\s+of\s+the\s+"
    r"((?:[A-Z][\w()&,'’\-]*\s+){0,14}?(?:Act|Code|Ordinance|Sanhita|Adhiniyam|Regulation)(?:,\s*|\s+)(?:\d{4}))",
    re.IGNORECASE | re.DOTALL)
SECTION_LIST_RE = re.compile(r"\bsections?\s+(\d+[A-Z]{0,3})", re.IGNORECASE)


def delegated_fields(text: str, doc_type: str) -> Dict:
    head = text[:5000]
    out: Dict = {}
    g = GAZETTE_NO_RE.search(head)
    if g:
        out["gazette_ref"] = re.sub(r"\s+", "", g.group(1)).upper().replace("GSR", "G.S.R.").replace("SO", "S.O.")
    if doc_type == "circular":
        m = CIRCULAR_NO_RE.search(head)
        if m:
            out["circular_no"] = m.group(1).strip()
    if doc_type != "circular":
        m = NOTIF_LINE_RE.search(head) or NOTIF_NO_RE.search(head)
        if m and not re.fullmatch(r"\d{1,3}\]?", m.group(1).strip()):
            out["notification_no"] = re.sub(r"\s+", " ", m.group(1)).strip(" .,]")
    files = FILE_NO_RE.findall(text[-3000:]) or FILE_NO_RE.findall(head)
    if files:
        out["file_no"] = files[-1].strip(" .,]")      # the F.No. in the sign-off block comes last
    m = SUBJECT_RE.search(head)
    if m:
        out["subject"] = m.group(1).strip()
    m = PLACE_DATE_RE.search(head)
    out["issued_date"] = (parse_date(m.group(1)) if m else None) or parse_date(head[:600])
    if not out["issued_date"]:
        m = DATED_RE.search(head)
        out["issued_date"] = parse_date(m.group(1)) if m else None
    mins = MINISTRY_RE.findall(head)
    if mins:
        out["issuing_authority"] = join(x.title() for x in mins[:2])
    p = POWERS_RE.search(text[:8000])
    if p:
        out["parent_act"] = re.sub(r"\s+", " ", p.group(2)).strip()
        secs = SECTION_LIST_RE.findall(p.group(1))
        if secs:
            out["parent_sections"] = join(secs)
        ym = YEAR_RE.search(out["parent_act"])
        if ym:
            out["parent_act_year"] = int(ym.group(1))
    return out


# ---- judgments -----------------------------------------------------------------------------------

COURT_RE = re.compile(
    r"\b(?:IN\s+THE\s+)?(SUPREME\s+COURT\s+OF\s+INDIA|HIGH\s+COURT\s+OF\s+(?:JUDICATURE\s+(?:AT|FOR)\s+)?[A-Z][A-Za-z &.]+?"
    r"|[A-Z][A-Za-z]+\s+HIGH\s+COURT|(?:NATIONAL\s+)?(?:COMPANY\s+LAW|GREEN)\s+(?:APPELLATE\s+)?TRIBUNAL"
    r"|INCOME\s+TAX\s+APPELLATE\s+TRIBUNAL|CUSTOMS,?\s+EXCISE\s+(?:AND|&)\s+SERVICE\s+TAX\s+APPELLATE\s+TRIBUNAL"
    r"|NATIONAL\s+CONSUMER\s+DISPUTES\s+REDRESSAL\s+COMMISSION|(?:DISTRICT|SESSIONS)\s+COURT[A-Za-z ,]*)"
    r"(?=\s*(?:\n|,|AT\b|BENCH|\(|$))",
    re.IGNORECASE)
PARTIES_RE = re.compile(r"(?m)^\s*(.{3,200}?)\s+(?:v\.|vs\.?|versus|V/s\.?)\s+(.{3,200}?)\s*$", re.IGNORECASE)
CORAM_RE = re.compile(r"\b(?:CORAM|BEFORE|PRESENT|BENCH)\s*:?\s*(.{5,400}?)(?:\n\s*\n|JUDGMENT|ORDER|Date|DATED|$)",
                      re.IGNORECASE | re.DOTALL)
JUDGE_RE = re.compile(r"(?:HON'?BLE\s+)?(?:(?:MR|MRS|MS|DR)\.?\s+)?(?:JUSTICE\s+)?([A-Z][A-Za-z.\s]{2,60}?)\s*,?\s*(?:C\.?\s?J\.?I?|J\.|JJ\.)",
                      re.IGNORECASE)
AUTHOR_RE = re.compile(r"(?m)^\s*([A-Z][A-Z.\s]{3,60}?),\s*J\.\s*$")
JUDGMENT_DATE_RE = re.compile(
    r"(?:DATE\s+OF\s+(?:JUDGMENT|DECISION|ORDER)|PRONOUNCED\s+ON|DECIDED\s+ON|JUDGMENT\s+DATED?|Dated?)\s*[:\-]?\s*"
    r"([0-9]{1,2}(?:st|nd|rd|th)?[\s./-]+[A-Za-z0-9]+[\s.,/-]+\d{4})", re.IGNORECASE)
# Only labels that always mean the decision date. A bare "dated ..." usually refers to the impugned order.
STRICT_DATE_LABEL_RE = re.compile(
    r"(?:DATE\s+OF\s+(?:JUDGMENT|DECISION|ORDER|PRONOUNCEMENT)|PRONOUNCED\s+ON|DECIDED\s+ON|JUDGMENT\s+(?:DELIVERED|PRONOUNCED)\s+ON)"
    r"\s*[:\-]?\s*([0-9]{1,2}(?:st|nd|rd|th)?[\s./-]+[A-Za-z0-9]+[\s.,/-]+\d{4}|[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE)
CASE_NO_RE = re.compile(
    r"\b((?:CIVIL|CRIMINAL|CRL\.?|C\.?A\.?|W\.?P\.?\s?\(?[A-Z]*\)?|WRIT\s+PETITION|SPECIAL\s+LEAVE\s+PETITION|SLP\s?\(?[A-Z]*\)?|"
    r"TRANSFER\s+PETITION|REVIEW\s+PETITION|BAIL\s+APPL(?:ICATION)?|FIRST\s+APPEAL|SECOND\s+APPEAL|"
    r"[A-Z][A-Za-z.]{0,10}\s?(?:APPEAL|PETITION|REVISION|SUIT|O\.?P\.?|M\.?A\.?|R\.?S\.?A\.?))"
    r"[A-Za-z().\s]{0,30}?(?:No|NO|Nos?)(?:\(s\))?\.?\s*[\d/\-, ]+\s*(?:of|OF|/)\s*\d{4})", re.I)
CITATION_RES = [
    re.compile(r"\bAIR\s+(?:\d{4}\s+)?[A-Z][A-Za-z]{1,10}\.?\s+\d+"),                      # AIR 1973 SC 1461
    re.compile(r"\(\d{4}\)\s+\d{1,3}\s+SCC(?:\s+\(Cri\))?\s+\d+"),                        # (2017) 10 SCC 1
    re.compile(r"\[\d{4}\]\s+\d*\s*S\.?C\.?R\.?\s+\d+"),                                    # [1950] SCR 88
    re.compile(r"\b\d{4}\s+INSC\s+\d+"),                                                    # 2023 INSC 123
    re.compile(r"\b\d{4}\s*:\s*[A-Z]{2,6}\s*(?:-[A-Z]{2,4})?\s*:\s*\d+(?:-[A-Z]+)?"),       # 2024:DHC:1234
    re.compile(r"\b\d{4}\s+SCC\s+On[Ll]ine\s+[A-Z][A-Za-z]{1,8}\s+\d+"),                    # 2021 SCC OnLine SC 123
    re.compile(r"\(\d{4}\)\s+\d{1,3}\s+(?:SCALE|JT|Cri\s?LJ|CTR|ITR|Comp\s?Cas)\s+\d+"),
    re.compile(r"\b\d{4}\s+Cri\.?\s?L\.?J\.?\s+\d+"),
]
STATUTE_CITE_RE = re.compile(
    r"\b(Section|Sec\.?|S\.|Article|Art\.?|Rule|Order)\s+(\d+[A-Z]{0,3}(?:\(\d+[a-z]?\))?)\s+(?:of\s+(?:the\s+)?)?"
    r"((?:\(?[A-Z][\w()&,'’\-.]*\s+){0,8}?(?:Act|Code|Rules|Regulations|Constitution(?:\s+of\s+India)?|Sanhita|Adhiniyam|IPC|Cr\.?P\.?C\.?|CPC|BNS|BNSS|BSA|NDPS|POCSO)(?:,?\s*\d{4})?)")
OUTCOME_RES = [
    ("allowed", re.compile(r"\b(?:appeal|petition|application|revision|writ)s?\s+(?:is|are|stands?)\s+(?:accordingly\s+)?allowed\b|\bset\s+aside\b|\bquashed\b", re.I)),
    ("dismissed", re.compile(r"\b(?:appeal|petition|application|revision|writ)s?\s+(?:is|are|stands?)\s+(?:accordingly\s+)?dismissed\b|\bdevoid\s+of\s+merit\b", re.I)),
    ("partly_allowed", re.compile(r"\bpartly\s+allowed\b|\ballowed\s+in\s+part\b", re.I)),
    ("disposed", re.compile(r"\b(?:is|are|stands?)\s+disposed\s+of\b", re.I)),
    ("remanded", re.compile(r"\bremand(?:ed)?\s+(?:back\s+)?to\b|\bremitted\s+back\b", re.I)),
    ("bail_granted", re.compile(r"\bbail\s+(?:is\s+)?granted\b|\breleased\s+on\s+bail\b", re.I)),
    ("bail_rejected", re.compile(r"\bbail\s+(?:application\s+)?(?:is\s+)?(?:rejected|refused|declined)\b", re.I)),
]


ROLE_SUFFIX_RE = re.compile(r"\s*(?:\.{2,}|…|-{2,})?\s*\b(?:Appellants?|Respondents?|Petitioners?|Applicants?|"
                            r"Plaintiffs?|Defendants?|Accused|Complainants?|Opp(?:osite)?\.?\s*Part(?:y|ies))\b.*$",
                            re.IGNORECASE)
HONORIFIC_RE = re.compile(r"\b(?:HON'?BLE|SHRI|SMT|KUM|MRS|MR|MS|DR|JUSTICE|THE)\b\.?\s*", re.IGNORECASE)


def party(name: str) -> Optional[str]:
    """'Ramesh Kumar ...Appellant' -> 'Ramesh Kumar'."""
    name = ROLE_SUFFIX_RE.sub("", name or "").strip(" .,:;-")
    return name or None


def judge_name(name: str) -> str:
    """"SHRI JUSTICE A. B. PATIL" -> "A. B. Patil"."""
    n = HONORIFIC_RE.sub("", name).strip(" .,")
    return n.title() if n.isupper() else n


def court_level(court: Optional[str]) -> Optional[str]:
    if not court:
        return None
    c = court.lower()
    if "supreme court" in c:
        return "supreme_court"
    if "high court" in c:
        return "high_court"
    if "tribunal" in c or "commission" in c:
        return "tribunal"
    return "lower_court"


# Law-report layouts (Supreme Court Reports and similar): parties on three lines, a standalone date line,
# and the bench in brackets: "[M. H. BEG, J., Y. V. CHANDRACHUD ... JJ.]".
SCR_MARK_RE = re.compile(r"SUPREME\s+COURT\s+REPORTS|\bS\.\s?C\.\s?R\.|\bINSC\b", re.I)
PARTIES_3LINE_RE = re.compile(r"(?m)^\s*([^\n]{3,160}?)\s*\n\s*(?:v\.|vs\.?|versus|V/s\.?)\s*\n\s*([^\n]{3,160}?)\s*$", re.I)
# Law reports print margin letters A-H beside lines: "A February 24, 1972 B".
DATE_LINE_RE = re.compile(r"(?m)^\s*(?:[A-H]\s+)?((?:[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+(?:1[89]|20)\d{2})|"
                          r"(?:\d{1,2}(?:st|nd|rd|th)?\s+[A-Z][a-z]{2,8},?\s+(?:1[89]|20)\d{2}))\s*(?:[A-H])?\s*$")
# One lazy run of non-bracket characters ending in the J./JJ./CJI marker: linear time, no nested repeats.
BENCH_RE = re.compile(r"[\[(]\s*([A-Z][^\[\]()]{3,400}?(?:\bC\.?\s?J\.?\s?I?|\bJ\s?[JIl]|\bJ))\.?\s*[\])]")
SCR_RUNNING_RE = re.compile(r"(\d{2,4})\s+SUPREME\s+COURT\s+REPORTS\s+\[((?:1[89]|20)\d{2})[\])]\s*(\d{1,2})\s*S\.?\s?C\.?\s?R")


def bench_names(block: str) -> List[str]:
    """'M. H. BEG, J., Y. V. CHANDRACHUD, P. N. BHAGWATI AND P. S. KAILASAM, JJ.' -> names."""
    block = re.sub(r"\s+", " ", block.replace("*", " "))
    parts = re.split(r",|\band\b|\bAND\b", block)
    out = []
    for p in parts:
        p = re.sub(r"\b(?:C\.?\s?J\.?\s?I?|JJ?\.?|CJI|J)\s*$", "", p.strip(" .")).strip(" .")
        if len(re.sub(r"[^A-Za-z]", "", p)) >= 3 and not re.fullmatch(r"(?:C\.?J|JJ?|CJI)", p):
            out.append(judge_name(p))
    return out


# JUDIS print-outs (the Supreme Court's own archive, 1950-2000s) open with a labelled block instead of a law-report header:
#   PETITIONER: X  Vs.  RESPONDENT: Y  DATE OF JUDGMENT: 18/12/1996  BENCH: A, B  CITATION: 1978 AIR 597 ...
JUDIS_PARTIES_RE = re.compile(r"PETITIONER:\s*(.{2,200}?)\s+V(?:s|ersus)\.?\s+RESPONDENT:\s*(.{2,200}?)\s+(?:DATE\s+OF|BENCH|CITATION|ACT:)",
                              re.I | re.S)
JUDIS_BENCH_RE = re.compile(r"\bBENCH:\s*(.{3,300}?)\s*(?:CITATION|CITATOR|ACT:|HEADNOTE|JUDGMENT:|BENCH:|$)", re.I | re.S)
JUDIS_CITATION_RE = re.compile(r"\bCITATION:\s*(.{5,200}?)\s*(?:CITATOR|ACT:|HEADNOTE|JUDGMENT:)", re.I | re.S)
SIGNATURE_DATE_RE = re.compile(r"(?:NEW\s+DELHI|DELHI|Dated|DATED)[\s;:,.\-]*([A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})", re.I)


def judgment_fields(text: str, given: Optional[Dict] = None) -> Dict:
    """Regex metadata for a judgment; values in `given` (from JSON fields) win over regex guesses."""
    given = given or {}
    head = text[:5000]
    # The judgment's own citation sits in the header (before para 1); later ones are precedents it cites.
    first_para = re.search(r"(?m)^\s*1\s*[.)]\s+\S", head)
    header = head[:first_para.start()] if first_para else head[:1200]
    tail = text[-6000:]
    out: Dict = {"document_type": "judgment", "status": "decided"}

    m = COURT_RE.search(head)
    court = given.get("court") or (re.sub(r"\s+", " ", m.group(1)).title() if m else None)
    if not given.get("court") and re.search(r"S\.?\s?C\.?\s?R\.?|\bINSC\b|\bSCC\b(?!\s*On[Ll]ine\s+(?!SC\b))",
                                            str(given.get("citation") or "")):
        court = "Supreme Court of India"          # the judgment's own reported citation is a Supreme Court one
    elif not given.get("court") and SCR_MARK_RE.search(text[:6000]) and (
            not court or "high court" in court.lower() and not re.search(r"IN\s+THE\s+HIGH\s+COURT", head[:800], re.I)):
        # A Supreme Court Reports page; a "High Court" match here is just the lower court being discussed.
        court = "Supreme Court of India"
    out["court"] = court
    out["court_level"] = court_level(court)
    if court and "supreme court" not in court.lower():
        out["jurisdiction"] = canonical_state(court) or canonical_state(court.split()[-1])
    else:
        out["jurisdiction"] = "Central" if court else None

    pm = PARTIES_3LINE_RE.search(header[:1500]) or PARTIES_RE.search(head)
    pet = party(given.get("petitioner") or (pm.group(1) if pm else ""))
    res = party(given.get("respondent") or (pm.group(2) if pm else ""))
    if pet:
        pet = re.sub(r"^\s*(?:[A-Z]\s+|\d{1,4}\s+)", "", pet).strip()    # law-report margin letters / page no.
    out["petitioner"], out["respondent"] = pet, res
    out["case_title"] = given.get("case_title") or (f"{pet} v. {res}" if pet and res else None)

    judges = given.get("judges")
    if not judges:
        bm = BENCH_RE.search(header[:2500])
        if bm:
            judges = join(bench_names(bm.group(1)))
    if not judges:
        cm = CORAM_RE.search(head)
        if cm:
            judges = join(judge_name(j) for j in JUDGE_RE.findall(cm.group(1)) if len(j.strip()) > 3)
    out["judges"] = judges
    am = AUTHOR_RE.search(head)
    out["author_judge"] = given.get("author_judge") or (am.group(1).title().strip() if am else None)

    # Order of trust: given > labelled date ("Date of judgment:") > the standalone date line of a law report
    # header. Never a date picked from the body (those are dates of events, not of the decision).
    # A law report prints the decision date on its own line right below the parties; look there first.
    after_parties = head[pm.end(): pm.end() + 700] if pm and pm.re is PARTIES_3LINE_RE else ""
    dl = DATE_LINE_RE.search(after_parties) or DATE_LINE_RE.search(head[:2500])
    dm = STRICT_DATE_LABEL_RE.search(head) or STRICT_DATE_LABEL_RE.search(tail)
    decided = (parse_date(dm.group(1)) if dm else None) or (parse_date(dl.group(1)) if dl else None) \
        or (parse_date(after_parties[:160]) if after_parties else None)
    out["decision_date"] = given.get("decision_date") or decided
    if out["decision_date"]:
        out["decision_year"] = int(out["decision_date"][:4])

    cn = CASE_NO_RE.search(head) or CASE_NO_RE.search(text[:12000])
    out["case_number"] = given.get("case_number") or (re.sub(r"\s+", " ", cn.group(1)).strip() if cn else None)

    cites = []
    for rx in CITATION_RES:
        cites.extend(rx.findall(header[:400]))       # a report's own citation is printed at the very top
    sr = SCR_RUNNING_RE.search(text[:8000])
    if sr and not any("S.C.R" in c.replace(" ", "") for c in cites):
        # Running header of page 2 ("622 SUPREME COURT REPORTS [1978] 2 S.C.R.") gives the first page - 1.
        cites.append(f"[{sr.group(2)}] {sr.group(3)} S.C.R. {int(sr.group(1)) - 1}")
    out["citation"] = given.get("citation") or join(cites[:3])
    cited = []
    for rx in CITATION_RES:
        cited.extend(rx.findall(text))
    out["cases_cited"] = join([c for c in cited if c not in cites][:40])
    label = {"art": "Art.", "rul": "r.", "ord": "O."}
    out["statutes_cited"] = join(f"{label.get(k.lower()[:3], 's.')} {n} {a.strip()}"
                                 for k, n, a in STATUTE_CITE_RE.findall(text)[:60])

    # JUDIS-format and signature-line fallbacks: only fill what the generic extraction could not find.
    top = text[:1200]
    if not out.get("court") and re.search(r"SUPREME\s+COURT\s+OF\s+INDIA", top, re.I):
        out["court"], out["court_level"], out["jurisdiction"] = "Supreme Court of India", "supreme_court", "Central"
    jp = JUDIS_PARTIES_RE.search(top)
    if jp and not out.get("case_title") and not given.get("case_title"):
        p1, p2 = party(jp.group(1)), party(jp.group(2))
        if p1 and p2:
            out["petitioner"], out["respondent"], out["case_title"] = p1, p2, f"{p1} v. {p2}"
    if not out.get("judges"):
        jb = JUDIS_BENCH_RE.search(top)
        if jb:
            names = [re.sub(r"\s+", " ", n).strip(" ,.") for n in re.split(r",|\bAND\b|;", jb.group(1)) if len(n.strip(" ,.")) > 2]
            out["judges"] = join(dict.fromkeys(names))
    if not out.get("citation"):
        jc = JUDIS_CITATION_RE.search(top)
        if jc:
            out["citation"] = re.sub(r"\s+", " ", jc.group(1)).strip()
    if not out.get("decision_date"):
        sig = SIGNATURE_DATE_RE.findall(text[-2500:])
        parsed = [parse_date(s) for s in sig]
        parsed = [d for d in parsed if d]
        if parsed:
            out["decision_date"] = parsed[-1]
            out["decision_year"] = int(parsed[-1][:4])
    for label, rx in OUTCOME_RES:
        if rx.search(tail):
            out["outcome"] = label
            break
    return {k: v for k, v in out.items() if v not in (None, "")}


# ---- classification -------------------------------------------------------------------------------

def classify(text: str, hint: Optional[str] = None) -> str:
    """Best-guess document_type for files without an India Code header (txt/json/pdf)."""
    if hint:
        h = hint.strip().lower()
        if h in DOC_TYPES:
            return h
        if h in INDIACODE_TYPES:
            return INDIACODE_TYPES[h][0]
        if h in ("judgement", "case", "case_law", "caselaw", "order_judgment"):
            return "judgment"
    head = text[:4000]
    scores = {
        "judgment": len(re.findall(r"\b(?:JUDGMENT|JUDGEMENT|Petitioner|Respondent|Appellant|CORAM|learned\s+counsel|"
                                   r"HON'?BLE|versus|v\.\s)", head, re.I)),
        "act": len(re.findall(r"\b(?:BE\s+it\s+enacted|An\s+Act\s+to|ARRANGEMENT\s+OF\s+SECTIONS|Short\s+title)", head, re.I)) * 3,
        "rule": len(re.findall(r"\b(?:These\s+rules\s+may\s+be\s+called|ARRANGEMENT\s+OF\s+RULES)", head, re.I)) * 3,
        "regulation": len(re.findall(r"\bThese\s+regulations\s+may\s+be\s+called", head, re.I)) * 3,
        "notification": len(re.findall(r"\bNOTIFICATION\b|G\.\s?S\.\s?R\.|S\.\s?O\.\s?\d+\(E\)", head)) * 2,
        "circular": len(re.findall(r"\bCIRCULAR\b|Office\s+Memorandum", head, re.I)) * 2,
        "ordinance": len(re.findall(r"\bORDINANCE\b", head)) * 2,
    }
    best, score = max(scores.items(), key=lambda kv: kv[1])
    return best if score >= 2 else "document"


CONSTITUTION_TITLE_RE = re.compile(r"^\s*(?:the\s+)?constitution\s+of\s+india\b(?!.*amendment)", re.I)


def normalize_identity(meta: Dict) -> Dict:
    """Fixes type/jurisdiction/year facts that the source gets wrong, after all extraction.

    - The Constitution is filed under state 'Acts' folders on India Code: it is Central and a constitution.
    - An act's year is the year in its title (the Juvenile Justice Act, 2015 is Act No. 2 of 2016);
      the source's year is kept as act_number's year only.
    """
    title = meta.get("title") or ""
    if CONSTITUTION_TITLE_RE.search(title):
        meta["document_type"] = "constitution"
        meta["jurisdiction"] = "Central"
    if meta.get("document_type") in ("act", "amendment_act", "repeal_act", "ordinance"):
        named = ACT_TITLE_YEAR_RE.search(title)
        years = TITLE_YEAR_RE.findall(title)
        if named:
            meta["act_year"] = int(named.group(1))
        elif len(set(years)) == 1:
            meta["act_year"] = int(years[0])
    if isinstance(meta.get("act_year"), str) and meta["act_year"].isdigit():
        meta["act_year"] = int(meta["act_year"])
    return meta


def extract_all(text: str, doc_type: str, given: Optional[Dict] = None) -> Dict:
    """Type-specific regex metadata. `given` is metadata already known (headers, JSON fields)."""
    given = given or {}
    if doc_type == "judgment":
        return judgment_fields(text, given)
    out: Dict = {}
    if doc_type in ("act", "amendment_act", "repeal_act", "ordinance", "constitution"):
        out.update(statute_fields(text))
    if doc_type in DELEGATED or doc_type == "ordinance":
        out.update({k: v for k, v in delegated_fields(text, doc_type).items() if v})
        if doc_type in ("rule", "regulation", "statute"):
            out.update({k: v for k, v in statute_fields(text).items() if k in ("short_title", "enacted_date")})
    if REPEALED_RE.search(text[:3000]) and doc_type not in ("repeal_act", "amendment_act"):
        out["mentions_repeal"] = True
    # Header/JSON values beat regex guesses for the same field.
    return {k: v for k, v in out.items() if v not in (None, "") and not given.get(k)}
