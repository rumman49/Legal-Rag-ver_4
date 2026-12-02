"""India Code (indiacode.gov.in) as a corpus source, read from the india-code-en project's local API cache.

    build_corpus.py --indiacode C:/Projects/india-code-en [more inputs, e.g. judgments] --out data/build_x

Reads, under <root>:
  work/indiacode_clean.jsonl  cleaned export of India Code's REST API (`india_code_en.py export` + `clean`):
                              metadata for every item, and section records (number, heading, official text,
                              amendment footnotes) for ~2,100 acts
  laws/<State>/<Kind>/*.md    full text of each law from its PDF (`india_code_en.py download`), for everything
                              that has no section records (state laws, rules, notifications, the Constitution, ...)

What it yields (RawDocs, processed by build.process_doc like any other input):
  * one document per act that has section records, built from those records: exact section numbers and
    headings (no PDF segmentation), amendment notes kept with each section, the preamble, and the schedules,
    which come from schedule records with text or else from the same act's laws/*.md
  * every laws/*.md whose act was NOT built from section records (no act is indexed twice), with India Code's
    metadata (enactment/enforcement dates, ministry, act id) added to what its header gives

Refresh the cache with `python india_code_en.py export && python india_code_en.py clean` in india-code-en.
"""
import html
import json
import logging
import re
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from app.corpus_build.loaders import RawDoc, load_any
from app.corpus_build.metadata import INDIACODE_TYPES, DELEGATED, canonical_state
from app.corpus_build.segmenter import Provision, segment

logger = logging.getLogger(__name__)

HANDLE_RE = re.compile(r"handle/(\d+/\d+)")
SOURCE_RE = re.compile(r"(?m)^- \*\*Source:\*\*\s*(\S+)")
YEAR_IN_TITLE_RE = re.compile(r"\b(1[6-9]\d{2}|20\d{2})\b")
AMENDING_ACT_RE = re.compile(r"\b(?:Act|Regulation|Ordinance|A\.O\.)\s+(\d+[A-Z]?)\s+of\s+(1[6-9]\d{2}|20\d{2})\b")
# India Code's repealed flag is often false for repealed acts whose title says so: "..., 1 of 1872 (Rep., Act 47 of 2023)"
REPEALED_TITLE_RE = re.compile(r"\(\s*Rep(?:\.|ealed\b)|\bRep\.,", re.IGNORECASE)
# The repeal note in a title: "..., 45 of 1860 (Rep., Act 45 of 2023)". Its year is not the act's year.
REP_NOTE_RE = re.compile(r"\(\s*Rep(?:\.|ealed\b).*$", re.IGNORECASE)
TYPE_RANK = {"Acts": 0, "Constitution of India": 0, "Repeal Acts": 1, "Spent Acts": 1, "Acts Not Enforced": 1,
             "Central Ordinance": 2, "Ordinance": 2, "Regulation": 3, "Regulation Under Article 240": 3,
             "Statute": 3, "Act Amendments": 8}


def _norm_title(t) -> str:
    t = REP_NOTE_RE.sub("", str(t or ""))
    return re.sub(r"[^a-z0-9]", "", t.lower())


def collections_counter(values) -> Optional[str]:
    from collections import Counter
    c = Counter(v for v in values if v)
    return c.most_common(1)[0][0] if c else None
# Translated editions ("The Constitution of India in Marathi", "... (Draft stage of translated ...)"): the English
# original is indexed; their kept pages only repeat it in part.
TRANSLATION_RE = re.compile(
    r"\bin\s+(?:Hindi|Marathi|Gujarati|Bengali|Tamil|Telugu|Kannada|Malayalam|Odia|Oriya|Punjabi|Urdu|Assamese|"
    r"Kashmiri|Kashimiri|Konkani|Maithili|Manipuri|Nepali|Sanskrit|Santhali|Sindhi|Sindi|Bodo|Dogri)\b|translat",
    re.IGNORECASE)
WHOLE_DOC_TYPES = {"Acts", "Act Amendments", "Repeal Acts", "Spent Acts", "Acts Not Enforced", "Central Ordinance",
                   "Ordinance", "Regulation", "Regulation Under Article 240", "Statute", "Constitution of India"}


# ---- text helpers ------------------------------------------------------------------------------------

def fix_replacement_chars(text: str) -> str:
    """India Code stores some dashes/quotes as U+FFFD. Between word characters ("Bankers\ufffd Books",
    "court\ufffds") it was an apostrophe; elsewhere ("apply\ufffd\n(a)") an em dash."""
    text = re.sub(r"(?<=[A-Za-z])\ufffd(?=s\b|\s+[A-Z])", "\u2019", text)
    text = re.sub(r"(?<=\w)\ufffd(?=\w)", "\u2019", text)
    return text.replace("\ufffd", "\u2014")


def html_to_text(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|<hr[^>]*>|</p>|</div>|</li>", "\n", s or "")
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return "\n".join(" ".join(l.split()) for l in s.splitlines() if l.strip())


def footnote_items(raw: Optional[str]) -> List[str]:
    """'<sup>1</sup>. Subs. by Act 104 of 1976, s. 2 ...<hr/> <sup>2</sup>. Omitted by ...' -> ['1. Subs. by ...', ...]"""
    if not raw:
        return []
    text = html_to_text(fix_replacement_chars(str(raw)))
    items = [l.strip() for l in text.split("\n") if l.strip()]
    return [re.sub(r"^(\d+)\s*\.\s*", r"\1. ", i) for i in items]


def amending_acts(notes: List[str]) -> List[str]:
    seen: List[str] = []
    for n in notes:
        for m in AMENDING_ACT_RE.finditer(n):
            ref = f"Act {m.group(1)} of {m.group(2)}"
            if ref not in seen:
                seen.append(ref)
    return seen


def _int(v) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def title_year(title: str, fallback=None) -> Optional[int]:
    years = YEAR_IN_TITLE_RE.findall(REP_NOTE_RE.sub("", title or ""))
    return int(years[-1]) if years else _int(fallback)


def handle_of(url: Optional[str]) -> Optional[str]:
    m = HANDLE_RE.search(url or "")
    return m.group(1) if m else None


# ---- metadata ----------------------------------------------------------------------------------------

def given_fields(rec: Dict, fallback: Optional[Dict] = None) -> Dict:
    """India Code record (an Acts / Rule / ... item, or a section when the act item is missing) -> RawDoc.given."""
    fb = fallback or {}
    kind = rec.get("type") if rec.get("type") != "Section" else "Acts"
    doc_type, status = INDIACODE_TYPES.get((kind or "").lower(), ("document", "unknown"))
    own = rec.get("title") if rec.get("type") != "Section" else rec.get("parent_act")
    title = " ".join((own or fb.get("parent_act") or "").split())
    repealed = rec.get("repealed") if rec.get("type") != "Section" else rec.get("parent_act_repealed")
    if repealed is True or str(repealed).lower() == "true" or REPEALED_TITLE_RE.search(title):
        status = "repealed"
    year = title_year(title, rec.get("year"))
    num = str(rec.get("act_number") or "").strip() or None
    g = {
        "title": title or None, "document_type": doc_type, "status": status, "collection": kind,
        "jurisdiction": canonical_state(rec.get("jurisdiction") or "") or rec.get("jurisdiction"),
        "department": rec.get("department_name"), "ministry": rec.get("ministry_name"),
        "source_url": rec.get("url"), "long_title": rec.get("long_title"),
        "enacted_date": rec.get("enactment_date"), "enforcement_date": rec.get("enforcement_date"),
        "issued_date": rec.get("issued_date") if doc_type in DELEGATED else None,
        "indiacode_act_id": rec.get("act_id"), "indiacode_handle": rec.get("handle"),
    }
    if doc_type in DELEGATED:
        g["parent_act"] = rec.get("parent_act")
        g["parent_act_year"], g["parent_act_number"] = _int(rec.get("year")), num
    else:
        g["act_year"] = year
        g["act_number"] = f"{num} of {year}" if num and year and " of " not in num else num
    for k, v in (("enacted_date", "enactment_date"),):
        if not g.get(k) and isinstance(rec.get(v), str):
            g[k] = rec[v]
    # Dates: ISO only (India Code sometimes gives just a year or free text).
    for k in ("enacted_date", "enforcement_date", "issued_date"):
        if g.get(k) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(g[k])):
            g.pop(k)
    return {k: v for k, v in g.items() if v not in (None, "", [])}


# ---- index of the cache ------------------------------------------------------------------------------

class IndiaCodeCache:
    def __init__(self, root: Path):
        self.root = Path(root)
        src = self.root / "work" / "indiacode_clean.jsonl"
        if not src.exists():
            raise FileNotFoundError(f"{src} not found: run `python india_code_en.py export` and `clean` first")
        self.items_by_handle: Dict[str, Dict] = {}
        self.act_items: Dict[str, Dict] = {}                  # act_id -> the act's own item
        self.sections: Dict[str, List[Dict]] = defaultdict(list)
        self.schedules: Dict[str, List[Dict]] = defaultdict(list)
        cands: Dict[str, List[Dict]] = defaultdict(list)
        with open(src, encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                t = r.get("type")
                if t == "Section":
                    if r.get("act_id") and (r.get("text") or r.get("title")):
                        self.sections[r["act_id"]].append(r)
                    continue
                self.items_by_handle[r["handle"]] = r
                if t in ("Schedule", "Appendix", "Annexure", "Form") and r.get("act_id"):
                    self.schedules[r["act_id"]].append(r)
                elif t in WHOLE_DOC_TYPES and r.get("act_id"):
                    cands[r["act_id"]].append(r)
        # Acts built from sections: those with at least one section that has text.
        self.sectioned = {a for a, secs in self.sections.items() if any(s.get("text") for s in secs)}
        # The item a set of sections belongs to. Amending acts, rules and notifications under an act share its
        # act_id, so pick the item whose title matches the sections' parent_act; else the best type, never an
        # amending act (it would give the act the amendment's title, type and year).
        for act_id, items in cands.items():
            parent = _norm_title(collections_counter(s.get("parent_act") for s in self.sections.get(act_id, [])))
            match = [i for i in items if parent and _norm_title(i.get("title")) == parent]
            pool = match or [i for i in items if i.get("type") != "Act Amendments"]
            if pool:
                self.act_items[act_id] = min(pool, key=lambda i: TYPE_RANK.get(i.get("type"), 9))
        self.sectioned_handles = {self.act_items[a]["handle"] for a in self.sectioned if a in self.act_items}
        logger.info(f"India Code cache: {len(self.items_by_handle)} items, {len(self.sectioned)} acts with "
                    f"section records")

    def law_files(self) -> Dict[str, Path]:
        """handle -> laws/**/*.md (reads only each file's header)."""
        out: Dict[str, Path] = {}
        laws = self.root / "laws"
        if not laws.exists():
            return out
        for p in laws.rglob("*.md"):
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    head = fh.read(3000)
            except OSError:
                continue
            m = SOURCE_RE.search(head)
            h = handle_of(m.group(1)) if m else None
            if h:
                out[h] = p
        return out


# ---- documents -----------------------------------------------------------------------------------------

def _section_sort_key(s: Dict) -> Tuple:
    num = str(s.get("section_number") or "")
    m = re.match(r"(\d+)", num)
    order = s.get("order") if isinstance(s.get("order"), int) else _int(s.get("order"))
    return (order if order is not None else 10 ** 6, int(m.group(1)) if m else 10 ** 6, num)


def section_provisions(secs: List[Dict], kind: str = "section") -> Tuple[List[Provision], List[str]]:
    provs, notes_all, seen = [], [], set()
    for s in sorted(secs, key=_section_sort_key):
        num = re.sub(r"[.\s]+$", "", str(s.get("section_number") or "").strip())
        heading = fix_replacement_chars(" ".join((s.get("title") or "").split())).rstrip(" .") or None
        body = fix_replacement_chars((s.get("text") or "").strip())
        if not num or (num, body[:200]) in seen:
            continue
        seen.add((num, body[:200]))
        if not body:
            body = "[No text on India Code]" if not heading or "omitted" not in heading.lower() else ""
        first = f"{num}. {heading}.\u2014{body}" if heading else f"{num}. {body}"
        notes = footnote_items(s.get("section_footnote"))
        notes_all += notes
        text = first.strip()
        if notes:
            text += "\n\nAmendment notes: " + " ".join(notes)
        provs.append(Provision(kind=kind, number=num, heading=heading, text=text,
                               extra={"indiacode_section_id": s.get("section_id"), "footnotes": notes}))
    return provs, notes_all


def md_text(md_path: Optional[Path]) -> str:
    if md_path is None:
        return ""
    try:
        raws = list(load_any(md_path))
        return raws[0].text if raws else ""
    except Exception as e:
        logger.warning(f"{md_path.name}: {e}")
        return ""


def schedule_provisions(cache: IndiaCodeCache, act_id: str, pdf_text: str) -> List[Provision]:
    """The act's schedules: from schedule records, or from its PDF text (laws/*.md), whichever has more text.
    India Code's schedule records are often a stub (the CPC's First Schedule record is a few lines; the
    Orders and Rules are only in the PDF)."""
    recs = []
    for r in sorted(cache.schedules.get(act_id, []), key=lambda r: _int(r.get("order")) or 0):
        text = html_to_text(fix_replacement_chars(r.get("schedule_description") or r.get("text") or ""))
        if len(text) >= 40:
            name = " ".join((r.get("title") or "Schedule").split()).title()
            recs.append(Provision(kind="schedule", heading=name, schedule=name, text=f"{name}\n{text}"))
    pdf = []
    if pdf_text:
        try:
            pdf = [p for p in segment(pdf_text, "act") if p.kind == "schedule" and len(p.text) >= 40]
        except Exception as e:  # the act is still indexed from its sections
            logger.warning(f"schedules from PDF text of {act_id}: {e}")
    size = lambda ps: sum(len(p.text) for p in ps)
    return pdf if size(pdf) > size(recs) else recs


def iter_indiacode(root, include_laws: bool = True, states: Optional[List[str]] = None) -> Iterator[RawDoc]:
    """All India Code documents as RawDocs: acts from section records, then the remaining laws/*.md files."""
    cache = IndiaCodeCache(Path(root))
    files = cache.law_files() if include_laws else {}
    wanted = {s.lower() for s in states or []}
    n_sec = n_md = n_dup = n_tr = n_pdf_better = 0
    use_pdf: set = set()   # handles of acts whose section records are much less complete than their PDF text

    for act_id in sorted(cache.sectioned):
        secs = cache.sections[act_id]
        item = cache.act_items.get(act_id)
        given = given_fields(item or secs[0], secs[0])
        if wanted and (given.get("jurisdiction") or "").lower() not in wanted:
            continue
        provs, notes = section_provisions(secs)
        if not provs:
            continue
        if item and item.get("preamble_description"):
            pre = html_to_text(fix_replacement_chars(item["preamble_description"]))
            if len(pre) > 30:
                provs.insert(0, Provision(kind="preamble", heading=item.get("preamble_title") or "Preamble", text=pre))
        md = files.get(item["handle"]) if item else None
        pdf_text = md_text(md)
        provs += schedule_provisions(cache, act_id, pdf_text)
        # Some acts have only part of their sections on India Code as records. If the PDF text is much longer,
        # index the PDF version instead (it is complete, if less precisely structured).
        if pdf_text and sum(len(p.text) for p in provs) < 0.6 * len(pdf_text):
            use_pdf.add(item["handle"])
            n_pdf_better += 1
            continue
        refs = amending_acts(notes)
        if refs:
            given["amended_by"] = "; ".join(refs)
        given["text_source"] = "indiacode_sections"
        n_sec += 1
        yield RawDoc(text="\n\n".join(p.text for p in provs), source_file=f"indiacode:{act_id}",
                     given=given, extraction="text", provisions=provs)

    for h, path in sorted(files.items(), key=lambda kv: str(kv[1])):
        if h in cache.sectioned_handles and h not in use_pdf:
            n_dup += 1
            continue
        if wanted and not ({x.lower() for x in path.parts} & wanted):
            continue
        rec = cache.items_by_handle.get(h)
        for raw in load_any(path):
            title = raw.given.get("title") or (rec or {}).get("title") or ""
            if TRANSLATION_RE.search(title):
                n_tr += 1
                continue
            if rec:
                extra = given_fields(rec)
                for k, v in extra.items():   # the .md header wins where it has the field
                    raw.given.setdefault(k, v)
            if REPEALED_TITLE_RE.search(title):
                raw.given["status"] = "repealed"
                y = title_year(title)
                if y and raw.given.get("act_year") and raw.given.get("act_year") != y:
                    raw.given["act_year"] = y          # the year in the title, not the repealing act's year
            raw.given["text_source"] = "pdf"
            n_md += 1
            yield raw
    logger.info(f"India Code: {n_sec} acts from section records, {n_md} laws from PDF text "
                f"({n_pdf_better} of them because their section records were incomplete), "
                f"{n_dup} PDF copies skipped because the act was built from section records, "
                f"{n_tr} translated editions skipped")


# ---- processing ------------------------------------------------------------------------------------

def process_raw(raw: RawDoc, opts: Dict):
    """build.process_doc for one RawDoc, in this process or a worker. Returns (row, records, reason, source)."""
    from app.corpus_build import build
    if opts.get("vocab_path") and not build._VOCAB:
        build._VOCAB = frozenset(w.strip().lower() for w in
                                 Path(opts["vocab_path"]).read_text(encoding="utf-8").split())
    try:
        row, recs, reason = build.process_doc(raw, opts)
    except Exception as e:
        row, recs, reason = None, [], f"error: {type(e).__name__}: {e}"
    return row, recs, reason, raw.source_file


def process_all(root, opts: Dict, workers: int = 1, include_laws: bool = True,
                states: Optional[List[str]] = None) -> Iterator[Tuple]:
    docs = iter_indiacode(root, include_laws, states)
    if workers <= 1:
        for raw in docs:
            yield process_raw(raw, opts)
        return
    with ProcessPoolExecutor(max_workers=workers) as ex:
        batch = []
        for raw in docs:
            batch.append(raw)
            if len(batch) >= workers * 16:
                yield from ex.map(process_raw, batch, [opts] * len(batch), chunksize=4)
                batch = []
        if batch:
            yield from ex.map(process_raw, batch, [opts] * len(batch), chunksize=4)
