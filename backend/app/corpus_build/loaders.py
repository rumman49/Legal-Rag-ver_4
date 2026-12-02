"""Loads source files into RawDoc records: .md (India Code), .txt, .json, .jsonl, .pdf (text layer + OCR).

JSON/JSONL records are mapped through FIELD_ALIASES, so common judgment datasets (Indian Kanoon exports,
Supreme Court Kaggle dumps, scraper output) load without a converter. A record needs one text field.
"""
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from app.corpus_build.metadata import canonical_state, parse_date, parse_indiacode_header, indiacode_fields

logger = logging.getLogger(__name__)

SUPPORTED = {".md", ".txt", ".json", ".jsonl", ".pdf", ".html", ".htm", ".docx"}

FIELD_ALIASES: Dict[str, List[str]] = {
    "text": ["text", "content", "body", "judgment", "judgement", "judgment_text", "judgement_text", "full_text",
             "doc", "raw_text", "page_content", "document"],
    "title": ["title", "case_title", "case_name", "name", "act_title", "act_name"],
    "court": ["court", "court_name", "docsource", "bench_court", "forum"],
    "decision_date": ["decision_date", "judgment_date", "judgement_date", "judgment_dates", "date_of_judgment",
                      "publishdate", "date"],
    "judges": ["judges", "bench", "coram", "judge"],
    "author_judge": ["author", "author_judge", "judgement_by", "judgment_by"],
    "petitioner": ["petitioner", "pet", "appellant", "petitioners"],
    "respondent": ["respondent", "res", "respondents"],
    "case_number": ["case_no", "case_number", "case_id", "diary_no"],
    "citation": ["citation", "citations", "reported_citation"],
    "neutral_citation": ["neutral_citation"],
    "document_type": ["document_type", "doc_type", "type", "category", "kind"],
    "jurisdiction": ["jurisdiction", "state"],
    "source_url": ["url", "link", "source_url", "source", "pdf_url"],
    "headnote": ["headnote", "head_note", "headnote_start", "summary", "abstract"],
    "outcome": ["outcome", "disposal", "result", "disposal_nature"],
    "act_year": ["act_year", "year"],
    "status": ["status"],
}
JUDGMENT_HINTS = ("judges", "bench", "coram", "petitioner", "respondent", "case_number", "court", "neutral_citation")


@dataclass
class RawDoc:
    text: str
    source_file: str
    given: Dict = field(default_factory=dict)       # metadata known before regex extraction
    pages: List[int] = field(default_factory=list)  # char offset where each page starts (PDF only)
    extraction: str = "text"                        # text | pdf_text | ocr | mixed
    ocr_pages: int = 0
    warnings: List[str] = field(default_factory=list)
    # Pre-segmented provisions (segmenter.Provision) from a structured source such as the India Code API
    # export; when set, process_doc uses them instead of running the regex segmenter.
    provisions: Optional[List] = None


# ---- JSON ----------------------------------------------------------------------------------------

def _scalar(v):
    if isinstance(v, list):
        if all(isinstance(x, str) for x in v):
            return "; ".join(x.strip() for x in v if x.strip())
        return None
    if isinstance(v, dict):
        return None
    return v


def map_record(rec: Dict, text_field: Optional[str] = None, require_text: bool = True) -> Optional[Dict]:
    """Maps one JSON object to {'text': ..., canonical fields...}. Nested 'metadata' dicts are merged."""
    flat = dict(rec)
    for nested in ("metadata", "meta", "attributes"):
        if isinstance(rec.get(nested), dict):
            flat = {**rec[nested], **{k: v for k, v in rec.items() if k != nested}}
    lower = {k.lower(): v for k, v in flat.items()}
    out: Dict = {}
    keys = {**FIELD_ALIASES, "text": ([text_field] if text_field else []) + FIELD_ALIASES["text"]}
    for canon, aliases in keys.items():
        for a in aliases:
            v = lower.get(a.lower())
            if canon == "text" and isinstance(v, list):    # list of pages / paragraphs
                v = "\n\n".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in v)
            v = _scalar(v) if canon != "text" else v
            if v not in (None, "", []):
                out[canon] = v
                break
    if require_text and (not isinstance(out.get("text"), str) or len(out["text"].strip()) < 50):
        return None
    if out.get("decision_date"):
        out["decision_date"] = parse_date(str(out["decision_date"])) or None
    if out.get("jurisdiction"):
        out["jurisdiction"] = canonical_state(str(out["jurisdiction"])) or out["jurisdiction"]
    if out.get("source_url") and not str(out["source_url"]).startswith(("http://", "https://")):
        out.pop("source_url")                     # "source" is often a label, not a link
    is_judgment = any(lower.get(h) not in (None, "", []) for h in JUDGMENT_HINTS) or \
        str(out.get("document_type", "")).lower().startswith(("judg", "case"))
    if is_judgment:
        out.pop("act_year", None)                 # a judgment's "year" is its decision year, not an act's
        if out.get("neutral_citation"):
            nc = out.pop("neutral_citation")
            out["citation"] = f"{out['citation']}; {nc}" if out.get("citation") and nc not in out["citation"] else (out.get("citation") or nc)
        if not out.get("document_type"):
            out["document_type"] = "judgment"
    else:
        out.pop("neutral_citation", None)
    if out.get("act_year") and not str(out["act_year"]).isdigit():
        out.pop("act_year")
    return {k: v for k, v in out.items() if v not in (None, "")}


def iter_json_records(path: Path) -> Iterator[Dict]:
    if path.suffix.lower() == ".jsonl":
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    logger.warning(f"{path.name}:{n}: not valid JSON, skipped")
        return
    data = json.loads(read_text(path))
    if isinstance(data, dict):
        # {"data": [...]} / {"records": [...]} wrappers, or a single record.
        for key in ("data", "records", "items", "documents", "judgments", "results"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    for rec in data:
        if isinstance(rec, dict):
            yield rec


def load_json(path: Path, text_field: Optional[str] = None) -> Iterator[RawDoc]:
    for i, rec in enumerate(iter_json_records(path)):
        mapped = map_record(rec, text_field)
        if not mapped:
            continue
        text = mapped.pop("text")
        name = mapped.get("title") or f"{path.stem}#{i}"
        yield RawDoc(text=text, source_file=f"{path.name}#{i}", given={**mapped, "record_title": name})


# ---- PDF + OCR -------------------------------------------------------------------------------------

_ocr_engine = None


def get_ocr_engine():
    """Returns a callable(PIL.Image) -> str, or None. Tries RapidOCR (pip only), then Tesseract."""
    global _ocr_engine
    if _ocr_engine is not None:
        return _ocr_engine or None
    try:
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR()

        def run(img):
            import numpy as np
            result, _ = engine(np.array(img.convert("RGB")))
            if not result:
                return ""
            # Each item: [box, text, score]; rebuild lines by box top coordinate.
            items = sorted(result, key=lambda r: (round(r[0][0][1] / 12), r[0][0][0]))
            lines, last_y, cur = [], None, []
            for box, txt, _score in items:
                y = round(box[0][1] / 12)
                if last_y is not None and y != last_y:
                    lines.append(" ".join(cur))
                    cur = []
                cur.append(txt)
                last_y = y
            if cur:
                lines.append(" ".join(cur))
            return "\n".join(lines)

        _ocr_engine = run
        return run
    except ImportError:
        pass
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        _ocr_engine = lambda img: pytesseract.image_to_string(img, lang="eng", config="--psm 6")
        return _ocr_engine
    except Exception:
        pass
    _ocr_engine = False
    return None


def load_pdf(path: Path, ocr: str = "auto", min_chars: int = 60) -> RawDoc:
    """Text layer page by page; pages with less than `min_chars` are OCR'd when ocr != 'off'.

    ocr: 'auto' (only empty pages), 'force' (every page), 'off'.
    """
    import pdfplumber
    texts, offsets, warnings = [], [], []
    ocr_pages = 0
    engine = get_ocr_engine() if ocr != "off" else None
    with pdfplumber.open(str(path)) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            t = ""
            if ocr != "force":
                try:
                    t = page.extract_text(x_tolerance=1.5, y_tolerance=3) or ""
                except Exception as e:
                    warnings.append(f"page {pno}: text extraction failed ({e})")
            if len(t.strip()) < min_chars and ocr != "off":
                if engine is None:
                    warnings.append(f"page {pno}: no text layer and no OCR engine installed")
                else:
                    try:
                        img = page.to_image(resolution=300).original
                        t = engine(img) or ""
                        ocr_pages += 1
                    except Exception as e:
                        warnings.append(f"page {pno}: OCR failed ({e})")
            offsets.append(sum(len(x) + 2 for x in texts))
            texts.append(t)
    n = len(texts)
    extraction = "ocr" if ocr_pages == n and n else ("mixed" if ocr_pages else "pdf_text")
    return RawDoc(text="\n\n".join(texts), source_file=path.name, pages=offsets, extraction=extraction,
                  ocr_pages=ocr_pages, warnings=warnings)


# ---- other formats ---------------------------------------------------------------------------------

def read_text(path: Path) -> str:
    """UTF-8 (with or without BOM), else Windows-1252 (common in court/government exports), never silent '�'."""
    data = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


BLOCK_TAGS = ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "section",
              "article", "table", "dd", "dt")


def html_to_text(html: str) -> str:
    """Visible text with block structure kept (judgment paragraphs and section lines stay on their own lines)."""
    try:
        import lxml.html
        root = lxml.html.fromstring(html)
        for bad in root.xpath("//script|//style|//noscript|//nav|//header|//footer|//form|//aside"):
            bad.drop_tree()
        for el in root.iter(*BLOCK_TAGS):
            el.tail = ("\n" + el.tail) if el.tail else "\n"
            if el.tag in ("p", "div", "li", "tr", "pre", "blockquote") and el.text:
                el.text = "\n" + el.text
        for td in root.iter("td", "th"):
            td.tail = (" | " + td.tail) if td.tail else " | "
        text = root.text_content()
    except Exception:
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
    import html as html_lib
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


def docx_to_text(path: Path) -> str:
    """Paragraphs and tables in document order (tables as ' | ' rows)."""
    import docx
    d = docx.Document(str(path))
    out: List[str] = []
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = "".join(n.text or "" for n in child.iter() if n.tag.endswith("}t"))
            out.append(t)
        elif tag == "tbl":
            for row in child.iter():
                if row.tag.endswith("}tr"):
                    cells = []
                    for cell in row.iter():
                        if cell.tag.endswith("}tc"):
                            cells.append(" ".join((n.text or "") for n in cell.iter() if n.tag.endswith("}t")).strip())
                    out.append(" | ".join(cells))
            out.append("")
    return "\n".join(out)


def records_to_docs(records: List[Dict], source: str = "api", text_field: Optional[str] = None,
                    type_hint: Optional[str] = None) -> List[RawDoc]:
    """Direct API ingestion: JSON objects (same field aliases as .json/.jsonl files) -> RawDocs.

    Raises ValueError listing the records that carry no usable text, so a caller learns about bad input
    instead of it being dropped silently.
    """
    docs, bad = [], []
    for i, rec in enumerate(records):
        mapped = map_record(rec, text_field) if isinstance(rec, dict) else None
        if not mapped:
            bad.append(i)
            continue
        text = mapped.pop("text")
        title = mapped.get("title") or f"{source}#{i}"
        if type_hint and not mapped.get("document_type"):
            mapped["document_type"] = type_hint
        docs.append(RawDoc(text=text, source_file=f"{source}#{i}" if not mapped.get("title") else str(title)[:150],
                           given={**mapped, "record_title": title}))
    if bad and not docs:
        raise ValueError(f"No record has a text field of 50+ characters (records {bad[:10]}).")
    for d in docs:
        d.warnings.extend([f"skipped records without text: {bad[:20]}"] if bad else [])
    return docs


# ---- dispatcher ----------------------------------------------------------------------------------

def load_any(path: Path, *, ocr: str = "auto", text_field: Optional[str] = None,
             type_hint: Optional[str] = None) -> Iterator[RawDoc]:
    """Yields one RawDoc per document in the file (JSON/JSONL files may hold many)."""
    suffix = path.suffix.lower()
    if suffix in (".json", ".jsonl"):
        for d in load_json(path, text_field):
            if type_hint and not d.given.get("document_type"):
                d.given["document_type"] = type_hint
            yield d
        return
    if suffix == ".pdf":
        d = load_pdf(path, ocr=ocr)
        d.given["title"] = path.stem
        d.given["title_from_filename"] = True
        if type_hint:
            d.given["document_type"] = type_hint
        yield d
        return
    if suffix in (".html", ".htm", ".docx"):
        d = RawDoc(text=html_to_text(read_text(path)) if suffix != ".docx" else docx_to_text(path),
                   source_file=path.name, given={"title": path.stem, "title_from_filename": True})
        if suffix != ".docx":
            t = re.search(r"<title[^>]*>(.*?)</title>", read_text(path), re.I | re.S)
            if t and len(t.group(1).strip()) > 3:
                d.given["title"] = re.sub(r"\s+", " ", t.group(1)).strip()
                d.given.pop("title_from_filename")
        if type_hint:
            d.given["document_type"] = type_hint
        yield d
        return
    raw = read_text(path)
    given: Dict = {}
    if suffix == ".md" and re.search(r"(?m)^- \*\*Jurisdiction:\*\*", raw[:3000]):
        header, raw = parse_indiacode_header(raw)
        given = {k: v for k, v in indiacode_fields(header).items() if v not in (None, "")}
    else:
        title = re.match(r"\s*#\s+(.+)", raw)
        given["title"] = title.group(1).strip() if title else path.stem
        if not title:
            given["title_from_filename"] = True
    if type_hint and "document_type" not in given:
        given["document_type"] = type_hint
    # A file under laws/<State>/<Kind>/ tells us the jurisdiction even without a header.
    if "jurisdiction" not in given:
        for part in path.parts[::-1][1:4]:
            st = canonical_state(part)
            if st:
                given["jurisdiction"] = st
                break
    yield RawDoc(text=raw, source_file=path.name, given=given)
