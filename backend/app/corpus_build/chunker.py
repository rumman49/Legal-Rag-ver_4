"""Provisions -> chunk records in the chunks.jsonl schema rag/corpus_store.py reads, plus filter fields.

- One provision (section / article / rule / schedule / paragraph group) is the retrieval unit; long ones
  are split on sub-section, clause, proviso and Explanation boundaries, never mid-clause when avoidable.
- Every chunk gets `heading_context` (Act (Jurisdiction) › Chapter › Section — heading), which is embedded
  with the text and fed to the reranker.
- Each document also gets one "card" chunk (title, type, jurisdiction, dates, long title, outline or
  case summary) so "what is the X Act about" style questions have a target.
- Judgment paragraphs are grouped by consecutive rhetorical role (facts / submissions / analysis / ...).
"""
import hashlib
import re
from typing import Dict, List, Optional

from app.corpus_build.segmenter import Provision

SCHEMA_VERSION = "2.1.0"
# e5 reads 512 tokens (~2000 chars of legal English) including the heading_context line, so no chunk may
# exceed max_chars * MAX_OVERSHOOT, and overview cards are capped at CARD_MAX_CHARS.
MAX_OVERSHOOT = 1.15
CARD_MAX_CHARS = 1700

BOUNDARY_RE = re.compile(
    r"\n(?=\s*(?:\d{0,3}\[)?\(\s*\d+[A-Z]{0,2}\s*\)|\s*(?:\d{0,3}\[)?\(\s*[a-z]{1,3}\s*\)|\s*\(\s*[ivxl]+\s*\)|"
    r"\s*Provided\b|\s*Explanation\b|\s*Illustrations?\b|\s*Exception\b)|\n\s*\n")
SENTENCE_RE = re.compile(r"(?<=[.;:])\s+(?=[A-Z(\"“])")
SUBSEC_RE = re.compile(r"^\s*(?:\d{0,3}\[)?\(\s*(\d+[A-Z]{0,2})\s*\)")
CLAUSE_RE = re.compile(r"^\s*(?:\d{0,3}\[)?\(\s*([a-z]{1,3})\s*\)")

REF_FIELD = {"section": "section_no", "article": "article_no", "rule": "rule_no", "regulation": "regulation_no"}
KIND_LABEL = {"section": "Section", "article": "Article", "rule": "Rule", "regulation": "Regulation"}

# Fields copied from document metadata onto every chunk (these are what queries filter on).
DOC_FIELDS = (
    "doc_id", "document_type", "status", "jurisdiction", "department", "source_url", "collection",
    "act_number", "act_year", "short_title", "enacted_date", "parent_act", "parent_act_year",
    "parent_act_number", "parent_sections", "gazette_ref", "notification_no", "circular_no", "issued_date",
    "issuing_authority", "subject", "amended_by", "extraction",
    "court", "court_level", "case_title", "case_number", "citation", "decision_date", "decision_year",
    "judges", "author_judge", "petitioner", "respondent", "outcome",
)


def _units(text: str, max_chars: int) -> List[str]:
    parts = [p.strip() for p in BOUNDARY_RE.split(text) if p and p.strip()]
    out: List[str] = []
    for p in parts:
        if len(p) <= max_chars:
            out.append(p)
            continue
        sents = SENTENCE_RE.split(p)
        cur = ""
        for s in sents:
            while len(s) > max_chars:      # one enormous sentence (tables, schedules): hard wrap on spaces
                cut = s.rfind(" ", 0, max_chars)
                cut = cut if cut > max_chars // 2 else max_chars
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(s[:cut].strip())
                s = s[cut:].strip()
            if cur and len(cur) + len(s) + 1 > max_chars:
                out.append(cur)
                cur = s
            else:
                cur = f"{cur} {s}".strip()
        if cur:
            out.append(cur)
    return out


def split_text(text: str, max_chars: int = 1500, min_chars: int = 300) -> List[str]:
    """Greedy packing of boundary units into chunks of at most max_chars; tiny tails merge backwards."""
    if len(text) <= max_chars:
        return [text]
    chunks: List[str] = []
    cur = ""
    for u in _units(text, max_chars):
        if cur and len(cur) + len(u) + 1 > max_chars:
            chunks.append(cur)
            cur = u
        else:
            cur = f"{cur}\n{u}" if cur else u
    if cur:
        if chunks and len(cur) < min_chars and len(chunks[-1]) + len(cur) + 1 <= max_chars * MAX_OVERSHOOT:
            chunks[-1] += "\n" + cur
        else:
            chunks.append(cur)
    return chunks


_DEVA = re.compile(r"[ऀ-ॿ]")
_MOJI = re.compile(r"[À-ɏ\u0080-¿]")


def not_english(text: str) -> bool:
    """The corpus and reranker are English: a chunk that is >30% Devanagari or >15% legacy-font garble is
    noise for retrieval (bilingual gazettes, old-font pages)."""
    letters = sum(c.isalpha() for c in text) or 1
    return len(_DEVA.findall(text)) / letters > 0.30 or len(_MOJI.findall(text)) / letters > 0.15


def _cid(*parts) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def doc_label(meta: Dict) -> str:
    title = meta.get("title") or meta.get("case_title") or meta.get("source_file")
    if meta.get("document_type") == "judgment":
        bits = [b for b in (meta.get("court"), meta.get("decision_year")) if b]
        return f"{title} ({', '.join(map(str, bits))})" if bits else title
    j = meta.get("jurisdiction")
    return f"{title} ({j})" if j and j != "Central" else title


def provision_label(p: Provision) -> str:
    if p.kind in KIND_LABEL and p.number:
        h = f" — {p.heading}" if p.heading else ""
        return f"{KIND_LABEL[p.kind]} {p.number}{h}"
    if p.kind == "schedule":
        return p.schedule if not p.heading or p.heading == p.schedule else f"{p.schedule} — {p.heading}"
    if p.kind == "preamble":
        return p.heading or "Preamble"
    if p.kind == "header":
        return "Case header"
    return f"Para {p.number}" if p.number else "Text"


def _record(meta: Dict, prov_path: str, heading_ctx: str, text: str, idx: int, count: int,
            p: Optional[Provision], chunker_hash: str, chunk_kind: str, ordinal: int = 0) -> Dict:
    rec = {
        # Position in the document is part of the id: labels can repeat, positions cannot.
        "chunk_id": _cid(meta["doc_id"], ordinal, prov_path, idx),
        "source_file": meta.get("source_file"),
        "document_type": meta.get("document_type"),
        "act_title": meta.get("title"),
        "act_year": meta.get("act_year") or meta.get("decision_year"),
        "part": p.part if p else None,
        "chapter_no": p.chapter_no if p else None,
        "chapter_title": p.chapter_title if p else None,
        "section_no": None,
        "section_heading": p.heading if p else None,
        "subsection": None,
        "clause": None,
        "sub_clause": None,
        "schedule": p.schedule if p else None,
        "provision_path": prov_path,
        "part_index": idx + 1,
        "part_count": count,
        "page_start": None,
        "page_end": None,
        "heading_context": heading_ctx,
        "text": text,
        "chunk_kind": chunk_kind,
        "schema_version": SCHEMA_VERSION,
        "chunker_hash": chunker_hash,
    }
    if p is not None:
        if p.kind in REF_FIELD and p.number:
            rec[REF_FIELD[p.kind]] = p.number
        m = SUBSEC_RE.match(text)
        if m:
            rec["subsection"] = m.group(1)
        m = CLAUSE_RE.match(text)
        if m:
            rec["clause"] = m.group(1)
        if p.extra.get("role"):
            rec["judgment_role"] = p.extra["role"]
        if p.extra.get("para_range"):
            rec["para_range"] = p.extra["para_range"]
    for f in DOC_FIELDS:
        if meta.get(f) not in (None, ""):
            rec[f] = meta[f]
    return rec


def group_judgment_paras(provs: List[Provision], max_chars: int) -> List[Provision]:
    """Consecutive paragraphs with the same role are packed together up to max_chars."""
    out: List[Provision] = []
    cur: Optional[Provision] = None
    first = last = None
    for p in provs:
        if p.kind != "para":
            if cur:                       # keep document order: flush the open group first
                out.append(cur)
                cur = None
            out.append(p)
            continue
        role = p.extra.get("role")
        if cur and cur.extra.get("role") == role and len(cur.text) + len(p.text) + 2 <= max_chars:
            cur.text += "\n\n" + p.text
            last = p.number
            cur.extra["para_range"] = f"{first}-{last}" if first != last else first
            continue
        if cur:
            out.append(cur)
        first = last = p.number
        cur = Provision(kind="para", number=p.number, text=p.text, extra={"role": role, "para_range": p.number})
    if cur:
        out.append(cur)
    return out


def card_text(meta: Dict, provs: List[Provision]) -> str:
    """Document-level overview chunk."""
    t = meta.get("document_type")
    lines = [f"{meta.get('title') or meta.get('case_title')}"]
    facts = {
        "Type": t, "Jurisdiction": meta.get("jurisdiction"), "Status": meta.get("status"),
        "Year": meta.get("act_year"), "Act number": meta.get("act_number"),
        "Enacted": meta.get("enacted_date"), "Department": meta.get("department"),
        "Parent act": meta.get("parent_act"), "Under sections": meta.get("parent_sections"),
        "Gazette ref": meta.get("gazette_ref"), "Notification no.": meta.get("notification_no"),
        "Circular no.": meta.get("circular_no"), "Issued": meta.get("issued_date"),
        "Subject": meta.get("subject"), "Amended by": meta.get("amended_by"),
        "Court": meta.get("court"), "Case no.": meta.get("case_number"), "Citation": meta.get("citation"),
        "Decided": meta.get("decision_date"), "Bench": meta.get("judges"), "Outcome": meta.get("outcome"),
    }
    lines += [f"{k}: {v}" for k, v in facts.items() if v not in (None, "")]
    if meta.get("long_title"):
        lines.append(meta["long_title"])
    if t == "judgment":
        if meta.get("headnote"):
            lines.append("Headnote: " + meta["headnote"][:1200])
        concl = [p.text for p in provs if p.extra.get("role") == "conclusion"]
        if concl:
            lines.append("Conclusion: " + concl[-1][:900])
        if meta.get("statutes_cited"):
            lines.append("Statutes cited: " + meta["statutes_cited"][:500])
    else:
        outline = []
        for p in provs:
            if p.kind in KIND_LABEL and p.number and p.heading:
                outline.append(f"{p.number}. {p.heading}")
        if outline:
            lines.append("Contents: " + "; ".join(outline)[:1400])
        elif provs:
            lines.append(provs[0].text[:700])
    return "\n".join(lines)


def chunk_document(meta: Dict, provs: List[Provision], chunker_hash: str,
                   max_chars: int = 1500, min_chars: int = 300, with_card: bool = True) -> List[Dict]:
    label = doc_label(meta)
    records: List[Dict] = []
    if meta.get("document_type") == "judgment":
        provs = group_judgment_paras(provs, max_chars)

    if with_card:
        card = card_text(meta, provs)
        if len(card) > CARD_MAX_CHARS:
            card = card[:card.rfind(";", 0, CARD_MAX_CHARS) if ";" in card[:CARD_MAX_CHARS] else CARD_MAX_CHARS]
        records.append(_record(meta, f"{label} › Overview", f"{label} › Overview", card,
                               0, 1, None, chunker_hash, "card"))

    # Paragraph-only documents (notifications, circulars): pack small paragraphs together.
    if provs and all(p.kind == "para" for p in provs) and meta.get("document_type") != "judgment":
        merged: List[Provision] = []
        for p in provs:
            if merged and len(merged[-1].text) + len(p.text) + 2 <= max_chars:
                merged[-1].text += "\n\n" + p.text
            else:
                merged.append(Provision(kind="para", number=str(len(merged) + 1), text=p.text))
        provs = merged

    # Heading-only fragments ("Preliminary", "## PART III", "*") carry no law: fold them into the next provision.
    folded: List[Provision] = []
    carry = ""
    for p in provs:
        if not p.number and p.kind not in ("header",) and len(re.sub(r"[\W_]", "", p.text)) < 40:
            carry = f"{carry}\n{p.text}".strip()
            continue
        if carry:
            p.text = f"{carry}\n{p.text}"
            carry = ""
        folded.append(p)
    if carry and folded:
        folded[-1].text += "\n" + carry
    provs = folded or provs

    seen_labels: Dict[str, int] = {}
    for ordinal, p in enumerate(provs, 1):
        plabel = provision_label(p)
        if p.kind == "para" and p.extra.get("role"):
            plabel = f"{p.extra['role'].title()} › ¶{p.extra.get('para_range', p.number)}"
        # Two provisions with the same label in one document (an amending act's inserted "section 5", two
        # untitled schedules) must stay separate provisions: suffix the repeat.
        seen_labels[plabel] = seen_labels.get(plabel, 0) + 1
        if seen_labels[plabel] > 1:
            plabel = f"{plabel} ({seen_labels[plabel]})"
        crumbs = [label]
        if p.part:
            crumbs.append(p.part)
        if p.chapter_no:
            crumbs.append(f"Chapter {p.chapter_no}" + (f" — {p.chapter_title}" if p.chapter_title else ""))
        crumbs.append(plabel)
        heading_ctx = " › ".join(crumbs)
        prov_path = " › ".join([label, plabel])
        pieces = split_text(p.text, max_chars, min_chars)
        for i, piece in enumerate(pieces):
            if not_english(piece):
                meta["dropped_non_english_chunks"] = meta.get("dropped_non_english_chunks", 0) + 1
                continue
            kind = "judgment_para" if meta.get("document_type") == "judgment" else "provision"
            records.append(_record(meta, prov_path, heading_ctx, piece, i, len(pieces), p, chunker_hash, kind,
                                   ordinal=ordinal))
    return records
