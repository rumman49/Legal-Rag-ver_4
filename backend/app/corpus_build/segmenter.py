"""Splits a cleaned document into provisions: sections / articles / rules, schedules, judgment paragraphs.

Indian statutes number sections as "8. Authentication of Aadhaar number.—(1) ...", not "Section 8", so the
section pattern keys on "<number>. <heading>.—". A monotonic-number guard stops list items and stray
numbered lines from being read as new sections.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

ROMAN = r"[IVXLC]+[A-Z]?"

TOC_MARK_RE = re.compile(
    r"(?m)^\s*(?:ARRANGEMENT\s+OF\s+(?:SECTIONS|RULES|REGULATIONS|CLAUSES|ARTICLES|PARAGRAPHS|ORDERS)\b|"
    r"(?:TABLE\s+OF\s+)?CONTENTS\s*$)", re.IGNORECASE)
BODY_START_RE = re.compile(
    r"(?m)^\s*(?:ACT\s+No\.?\s*[\dIVXLC]+\s+OF\s+\d{4}|An\s+Act\s+(?:to|further|for)\b|BE\s+it\s+enacted|WHEREAS\b|"
    r"In\s+exercise\s+of\b|WE,?\s+THE\s+PEOPLE\s+OF\s+INDIA|"
    # Section 1 only: a footnote number counts as a prefix only when "[" follows ("2[1."), never "11."
    r"(?:[A-Z]{3,}\s+)?(?:\d{1,3}\[)?\[?(?<!\d)1\.\s*.{2,250}?(?:\.\s?[—–]|[.:]\s*-{1,2}\s*\S))"
    r"|\bBE\s+it\s+enacted\b", re.IGNORECASE)
# A contents list is a few thousand characters per hundred sections; a "cut" larger than this means the
# body start was missed and real law would be deleted, so nothing is removed instead.
MAX_FRONT_MATTER = 60000
ABBREV_LINE_RE = re.compile(r"^\s*(?:LIST\s+OF\s+ABBREVIATIONS.*|\S.{0,25}\s…\s.{0,60})$", re.IGNORECASE)

CHAPTER_RE = re.compile(rf"^\s*(?:##\s*)?CHAPTER\s+({ROMAN}|\d+[A-Z]?)\b\.?\s*[—–:-]?\s*(.*)$", re.IGNORECASE)
PART_RE = re.compile(rf"^\s*(?:##\s*)?PART\s+({ROMAN}|\d+[A-Z]?)\b\.?\s*[—–:-]?\s*(.*)$", re.IGNORECASE)
SCHEDULE_RE = re.compile(
    r"^\s*(?:##\s*)?(?:THE\s+)?((?:FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|ELEVENTH|TWELFTH)\s+)?"
    r"SCHEDULE\b\s*([IVXLC]+|\d+)?\s*[—–:-]?\s*(.{0,120})$", re.IGNORECASE)
# "4[5A. Heading.—" : a footnote number is only a prefix when "[" follows it.
# The heading/body dash: "—", "–", ".-", ". -", ".--", or a spaced " - " (state acts); never a word hyphen.
SECTION_RE = re.compile(
    r"^\s*\*?(?:\d{1,3}(?=\[))?\[?\s*(\d{1,4}[A-Z]{0,4})\.\s*(?:\[)?([^\n]{2,300}?)\s*"
    r"(?:[.:]?\s*[—–]+|[.:]\s*-{1,2}|\s-{1,2}(?=\s|\())\s*(.*)$")
# Section starts that the converter ran into the previous line: "... at once. 2. Definitions:- In this Act"
INLINE_SECTION_RE = re.compile(
    r"(?:(?<=[.;:\]])|(?<=[A-Z]{3}))\s+(?=\[?\d{1,4}[A-Z]{0,3}\.\s+[A-Z][^\n]{2,150}?(?:\.\s?[—–]|[.:]\s*-{1,2}\s*\S))")
LONE_NUMBER_RE = re.compile(r"(?m)^(\s*\[?\d{1,4}[A-Z]{0,3}\.)\s*\n\s*(?=\S)")
# A short Title-Case sub-heading run into the section line: "Right to Equality 14. Equality before law.—"
_SEC_START = r"(?=\*?\[?\d{1,4}[A-Z]{0,3}\.\s+[A-Z][^\n]{2,150}?(?:\.\s?[—–]|[.:]\s*-{1,2}\s*\S))"
# "...punished with life. Of Robbery and dacoity 390. Robbery.—": a chapter title glued to the previous line
CHAPTER_TITLE_MIDLINE_RE = re.compile(r"(?<=[.\];:])[ \t]+(?=Of\s+[A-Za-z,;' ]{3,90}?\s+\d{1,4}[A-Z]{0,3}\.\s+[A-Z]"
                                      r"[^\n]{2,150}?(?:\.\s?[—–]|[.:]\s*-{1,2}\s*\S))")
LEAD_IN_RE = re.compile(r"(?m)^((?:[A-Z][a-z]+(?:\s+(?:[A-Z][a-z]+|of|to|and|the|in|for)){0,6})|"
                        r"(?:Of\s+[A-Za-z,;' ]{3,90}?))\s+" + _SEC_START)
SECTION_NOHEAD_RE = re.compile(r"^\s*\*?(?:\d{1,3}(?=\[))?\[?\s*(\d{1,4}[A-Z]{0,4})\.\s*(\(\s*1\s*\).*)$")
# Texts whose margin headings were lost ("21. No person shall be deprived ..."): number + capitalised text.
PLAIN_SECTION_RE = re.compile(r"^\s*\*?(?:\d{1,3}(?=\[))?\[?\s*(\d{1,4}[A-Z]{0,3})\.\s+(?=\(\s*1\s*\)|[A-Z“\"‘'])")
MAX_HEADING = 150
PARA_NO_RE = re.compile(r"^\s*(?:\[?\s*)?(\d{1,3})\s*[.)]\s+(?=\S)")

LABEL_BY_TYPE = {
    "constitution": "article", "rule": "rule", "regulation": "regulation",
}


@dataclass
class Provision:
    kind: str                       # preamble | section | article | rule | regulation | schedule | para | header
    number: Optional[str] = None
    heading: Optional[str] = None
    text: str = ""
    chapter_no: Optional[str] = None
    chapter_title: Optional[str] = None
    part: Optional[str] = None
    schedule: Optional[str] = None
    extra: Dict = field(default_factory=dict)


def _base_int(num: str) -> int:
    m = re.match(r"\d+", num or "")
    return int(m.group(0)) if m else -1


# Footnote items ("1. Ins. by Act ...", "2. Subs. by ...") are not contents entries.
RUNON_ITEM_RE = re.compile(r"(?:^|\s)\[?\d{1,4}[A-Z]{0,3}\.\s+(?!Ins\.|Subs\.|Omitted\b|Rep\.|Added\b|Renumbered\b|"
                           r"The\s+words?\b|Vide\b)[A-Z\[“\"]")


def is_runon_toc(line: str) -> bool:
    """'1. Name of the Union. 2. Admission of States. 3. Formation ...' : a contents line, not a provision."""
    return len(RUNON_ITEM_RE.findall(line)) >= 3


def remove_front_matter(text: str) -> Tuple[str, bool]:
    """Drops the abbreviation list and the 'ARRANGEMENT OF SECTIONS' table of contents."""
    lines = [l for l in text.split("\n") if not ABBREV_LINE_RE.match(l)]
    text = "\n".join(lines)
    mark = TOC_MARK_RE.search(text)
    if not mark:
        return text, False
    for start in BODY_START_RE.finditer(text, mark.end()):
        line_end = text.find("\n", start.start())
        line = text[start.start(): line_end if line_end != -1 else len(text)]
        if is_runon_toc(line):          # a run-on contents line that happens to contain ".—"
            continue
        if start.start() - mark.start() > min(MAX_FRONT_MATTER, 0.35 * len(text)):
            return text, False          # implausibly long "contents": keep everything
        # Keep the title block above the TOC (the act's name) and resume at the first body line.
        return text[:mark.start()].rstrip() + "\n\n" + text[start.start():].lstrip(), True
    return text, False


def _next_title(lines: List[str], i: int) -> Tuple[Optional[str], int]:
    """The heading line right after 'CHAPTER III' ('AUTHENTICATION'), if it is an uppercase title."""
    j = i + 1
    while j < len(lines) and not lines[j].strip():
        j += 1
    if j < len(lines):
        s = lines[j].strip()
        if 2 < len(s) <= 140 and s.upper() == s and re.search(r"[A-Z]{3}", s) and not SECTION_RE.match(s):
            return s.title(), j
    return None, i


def _match_section(s: str, plain: bool):
    """(number, heading or None, strict) for a provision-start line, else None.

    strict=True means the match is weaker (no heading, or an implausible one), so the caller only accepts
    it when the number follows the previous one closely.
    """
    if is_runon_toc(s):
        return None
    m = SECTION_RE.match(s)
    if m:
        head = m.group(2).strip(" .[]*")
        # A real marginal heading is short and is one phrase; a long one is body text that had a dash.
        if len(head) <= MAX_HEADING and not re.search(r"[a-z]\.\s+[A-Z]", head):
            return m.group(1), head, False
        return m.group(1), None, True
    m = SECTION_NOHEAD_RE.match(s)
    if m:
        return m.group(1), None, False
    if plain:
        m = PLAIN_SECTION_RE.match(s)
        if m:
            return m.group(1), None, True
    return None


def segment_statute(text: str, doc_type: str) -> List[Provision]:
    """Dash-headed sections first; if the text clearly numbers provisions without headings (margin notes lost
    in conversion), re-segment in plain mode and keep whichever finds more provisions."""
    text, _ = remove_front_matter(text)
    # Layout repairs: "1." alone on a line joins its text; run-in section starts get their own line
    # (contents lines are left alone: their entries have no ".—" dash).
    text = LONE_NUMBER_RE.sub(r"\1 ", text)
    text = CHAPTER_TITLE_MIDLINE_RE.sub("\n", text)
    text = LEAD_IN_RE.sub("\\1\n", text)
    text = "\n".join(l if is_runon_toc(l) else INLINE_SECTION_RE.sub("\n", l) for l in text.split("\n"))
    dash = _segment_statute(text, doc_type, plain=False)
    found = sum(p.kind not in ("preamble", "schedule") for p in dash)
    plain_lines = sum(bool(PLAIN_SECTION_RE.match(l)) for l in text.split("\n"))
    if plain_lines >= 3 and found < 0.9 * plain_lines:
        plain = _segment_statute(text, doc_type, plain=True)
        if sum(p.kind not in ("preamble", "schedule") for p in plain) > found:
            return plain
    return dash


def _segment_statute(text: str, doc_type: str, plain: bool) -> List[Provision]:
    label = LABEL_BY_TYPE.get(doc_type, "section")
    lines = text.split("\n")
    out: List[Provision] = []
    cur = Provision(kind="preamble", heading="Preamble")
    buf: List[str] = []
    chapter_no = chapter_title = part = schedule = None
    last_num = 0
    in_schedule = False

    def flush():
        nonlocal buf, cur
        body = "\n".join(buf).strip()
        if body:
            cur.text = body
            out.append(cur)
        buf = []

    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if in_schedule and s:
            # A schedule heading inside a contents list, or a schedule printed mid-act: the main numbering
            # resuming (next section with a proper heading, or section 1 when none has been seen) ends it.
            hit = _match_section(s, False)
            if hit and hit[1]:
                n = _base_int(hit[0])
                if (last_num and last_num < n <= last_num + 3) or (not last_num and n == 1):
                    in_schedule = False
        sched = SCHEDULE_RE.match(s) if s and len(s) < 140 and not is_runon_toc(s) else None
        if sched and (s.startswith("##") or s.upper() == s):
            flush()
            ordinal = (sched.group(1) or "").strip().title()
            schedule = " ".join(x for x in (ordinal, "Schedule", sched.group(2) or "") if x).strip()
            title = sched.group(3).strip() or None
            in_schedule = True
            cur = Provision(kind="schedule", heading=title or schedule, schedule=schedule,
                            chapter_no=None, part=part)
            i += 1
            continue
        is_heading = bool(s) and len(s) < 160 and not in_schedule and (s.startswith("##") or s.upper() == s)
        ch = CHAPTER_RE.match(s) if is_heading else None
        if ch:
            flush()
            chapter_no = ch.group(1).upper()
            chapter_title = ch.group(2).strip(" .—-") or None
            if not chapter_title:
                chapter_title, i = _next_title(lines, i)
            cur = Provision(kind="heading_gap", chapter_no=chapter_no, chapter_title=chapter_title, part=part)
            i += 1
            continue
        pt = PART_RE.match(s) if is_heading else None
        if pt:
            flush()
            part_title = pt.group(2).strip(" .—-") or None
            if not part_title:
                part_title, i = _next_title(lines, i)
            part = f"Part {pt.group(1).upper()}" + (f" — {part_title}" if part_title else "")
            chapter_no = chapter_title = None
            cur = Provision(kind="heading_gap", part=part)
            i += 1
            continue
        if not in_schedule and s:
            hit = _match_section(s, plain)
            if hit:
                num, heading, strict = hit
                n = _base_int(num)
                same = num.upper() == (cur.number or "").upper()
                if strict:
                    ok = (last_num == 0 and n <= 2) or (last_num <= n <= last_num + 3)
                else:
                    ok = (last_num == 0 and n <= 5) or (last_num <= n <= last_num + 25)
                if ok and not same:
                    flush()
                    cur = Provision(kind=label, number=num, heading=heading, chapter_no=chapter_no,
                                    chapter_title=chapter_title, part=part)
                    last_num = n
                    buf.append(s)
                    i += 1
                    continue
        buf.append(line)
        i += 1
    flush()
    # Text between a CHAPTER heading and its first section (rare) is kept as its own block.
    for p in out:
        if p.kind == "heading_gap":
            p.kind = "preamble"
            p.heading = p.chapter_title or p.part or "Preliminary"
    return out


def segment_paragraphs(text: str, doc_type: str) -> List[Provision]:
    """Notifications, circulars, orders and unknown documents: blank-line paragraphs (never truncated;
    the chunker splits long ones)."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    return [Provision(kind="para", number=str(n), heading=None, text=b) for n, b in enumerate(blocks, 1)]


# ---- judgments -----------------------------------------------------------------------------------

ROLE_PATTERNS = [
    ("conclusion", re.compile(r"\b(?:appeal|petition|application|writ|revision)s?\s+(?:is|are|stands?)\s+(?:hereby\s+)?"
                              r"(?:allowed|dismissed|disposed)|\bin\s+(?:view|the\s+light)\s+of\s+(?:the\s+)?(?:above|foregoing)|"
                              r"\bwe\s+(?:accordingly|therefore)\b|\bordered\s+accordingly|\bno\s+order\s+as\s+to\s+costs|"
                              r"\bpending\s+applications?\b|\bset\s+aside\b|\bquashed\b", re.I)),
    ("issues", re.compile(r"\b(?:question|issue|point)s?\s+(?:that\s+)?(?:arise|arises|for\s+(?:our\s+)?(?:consideration|determination))|"
                          r"\bthe\s+(?:short|moot|only)\s+question\b|\bpoints?\s+for\s+determination", re.I)),
    ("submissions", re.compile(r"\blearned\s+(?:senior\s+)?(?:counsel|advocate|A\.?S\.?G|Solicitor|Attorney|APP|PP)\b|"
                               r"\b(?:submitted|contended|argued|urged)\s+that\b|\bon\s+behalf\s+of\s+the\s+(?:appellant|respondent|petitioner)", re.I)),
    ("facts", re.compile(r"\b(?:brief\s+)?facts\b|\bFIR\b|\bcharge[- ]?sheet\b|\bthe\s+(?:appellant|petitioner|accused|deceased|plaintiff)\s+"
                         r"(?:was|had|is|filed)\b|\bon\s+\d{1,2}[./]\d{1,2}[./]\d{2,4}\b|\btrial\s+court\b", re.I)),
    ("analysis", re.compile(r"\bwe\s+(?:have\s+)?(?:considered|perused|are\s+of\s+the\s+(?:view|opinion)|find|hold)\b|"
                            r"\bin\s+our\s+(?:view|opinion|considered)\b|\bthis\s+court\s+(?:in|has\s+held)\b|"
                            r"\b(?:held|observed)\s+(?:as\s+follows|that)\b|\bratio\b", re.I)),
]


def classify_role(text: str, position: float) -> str:
    scores = {role: len(rx.findall(text)) for role, rx in ROLE_PATTERNS}
    if position > 0.85 and scores["conclusion"]:
        return "conclusion"
    if position < 0.3 and scores["facts"] >= max(scores["analysis"], 1) and not scores["submissions"]:
        return "facts"
    scores["conclusion"] = scores["conclusion"] if position > 0.7 else 0
    role, best = max(scores.items(), key=lambda kv: kv[1])
    if best == 0:
        return "facts" if position < 0.25 else ("conclusion" if position > 0.92 else "analysis")
    return role


# Where the court's own text begins. Everything before it in a law report is the reporter's headnote,
# case-law lists and appearances: useful for search, but NOT the court's words.
JUDGMENT_START_RE = re.compile(
    r"(?m)^\s*(?:J\s?U\s?D\s?G\s?(?:E\s?)?M\s?E\s?N\s?T|O\s?R\s?D\s?E\s?R|Judgment\s*/\s*Order\s+of\s+the\s+Supreme\s+Court|"
    r"(?:The\s+)?Judgment\s+of\s+the\s+Court\s+was\s+delivered\s+by\b.*|"
    r"(?:The\s+)?(?:following\s+)?Judgments?\s+(?:of\s+the\s+Court\s+)?(?:were|was)\s+delivered\b.*)\s*:?\s*$",
    re.I)


def segment_judgment(text: str) -> List[Provision]:
    """Case header, the reporter's headnote (if any), then the judgment's paragraphs with rhetorical roles."""
    m = JUDGMENT_START_RE.search(text)
    if m and 300 < m.start() < 0.6 * len(text):
        pre, body = text[:m.start()], text[m.start():]
    else:
        pre, body = "", text
    if not pre:
        return _segment_judgment_body(body)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", pre) if b.strip()]
    if len(blocks) == 1:            # no blank lines (PDF text): split the headnote on the first 1500 chars
        first, rest = blocks[0][:1500], blocks[0][1500:]
        cut = first.rfind("\n", 0, 1500)
        blocks = [blocks[0][:cut], blocks[0][cut:]] if cut > 200 and rest else blocks
    if len(blocks[0]) > 2500:                       # still one blob (no newlines at all): keep only the opening as header
        flat = re.sub(r"\s+", " ", blocks[0])
        cut = flat.find(". ", 600)
        cut = cut + 1 if 0 < cut < 1800 else 900
        blocks = [flat[:cut], flat[cut:]] + blocks[1:]
    out = [Provision(kind="header", heading="Case header", text=blocks[0], extra={"role": "header"})]
    for n, b in enumerate(blocks[1:], 1):
        out.append(Provision(kind="para", number=f"H{n}", text=b, extra={"role": "headnote"}))
    return out + _segment_judgment_body(body, roles_from=0)


def _sentence_blocks(text: str, target: int = 1200) -> List[str]:
    """Splits a long run of text into ~target-char pieces at sentence ends. Used only where the source has no usable paragraph
    structure (older, unnumbered or multi-opinion judgments), so that one giant block is not indexed as a single 'paragraph'."""
    flat = re.sub(r"\s+", " ", text).strip()
    out, start = [], 0
    while start < len(flat):
        end = min(start + target, len(flat))
        if end < len(flat):
            cut = max(flat.rfind(". ", start + target // 2, start + int(target * 1.5)), flat.rfind("? ", start + target // 2, end))
            end = cut + 1 if cut > start else min(start + int(target * 1.5), len(flat))
        out.append(flat[start:end].strip())
        start = end
    return [b for b in out if b]


def _segment_judgment_body(text: str, roles_from: int = 0) -> List[Provision]:
    """Header (parties, coram, dates) + numbered paragraphs, each tagged with its rhetorical role."""
    lines = text.split("\n")
    starts: List[Tuple[int, int]] = []   # (line index, para number)
    expect = 1
    for i, l in enumerate(lines):
        m = PARA_NO_RE.match(l)
        if m and expect <= int(m.group(1)) <= expect + 2:
            starts.append((i, int(m.group(1))))
            expect = int(m.group(1)) + 1
    out: List[Provision] = []
    if len(starts) >= 3:
        header = "\n".join(lines[:starts[0][0]]).strip()
        if len(header) > 3500:
            # Numbering only starts late (or restarts per opinion): most of the text sits before the first numbered
            # paragraph. Keep the opening as the header and cut the rest into sentence-bounded segments ("S<n>"), which
            # are machine segments, not the court's paragraph numbers.
            flat = re.sub(r"\s+", " ", header)
            cut = flat.find(". ", 600)
            cut = cut + 1 if 0 < cut < 1800 else 900
            out.append(Provision(kind="header", heading="Case header", text=flat[:cut], extra={"role": "header"}))
            for j, piece in enumerate(_sentence_blocks(flat[cut:]), 1):
                out.append(Provision(kind="para", number=f"S{j}", text=piece))
        elif header:
            out.append(Provision(kind="header", heading="Case header", text=header, extra={"role": "header"}))
        for k, (li, no) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
            body = "\n".join(lines[li:end]).strip()
            if len(body) > 20000:                     # a "paragraph" this long (modern ones are chunked by the chunker) is several: keep its number on the first piece
                for j, piece in enumerate(_sentence_blocks(body), 1):
                    out.append(Provision(kind="para", number=str(no) if j == 1 else f"{no}.S{j}", text=piece))
            else:
                out.append(Provision(kind="para", number=str(no), text=body))
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
        if blocks and len(blocks[0]) > 2500:
            # No blank lines: the "first block" is really the whole text. Keep only the opening as the header.
            flat = re.sub(r"\s+", " ", blocks[0])
            cut = flat.find(". ", 600)
            cut = cut + 1 if 0 < cut < 1800 else 900
            blocks = [flat[:cut]] + [flat[cut:]] + blocks[1:]
        if blocks:
            out.append(Provision(kind="header", heading="Case header", text=blocks[0], extra={"role": "header"}))
        n = 0
        for b in blocks[1:]:
            for piece in (_sentence_blocks(b) if len(b) > 3500 else [b]):
                n += 1
                # "S<n>" marks a machine-made segment of an unnumbered judgment: it is NOT the court's paragraph number.
                out.append(Provision(kind="para", number=f"S{n}" if len(b) > 3500 or len(blocks) < 4 else str(n), text=piece))
    paras = [p for p in out if p.kind == "para"]
    for idx, p in enumerate(paras):
        p.extra["role"] = classify_role(p.text, idx / max(len(paras) - 1, 1))
    return out


def segment(text: str, doc_type: str) -> List[Provision]:
    if doc_type == "judgment":
        return segment_judgment(text)
    if doc_type in ("act", "amendment_act", "repeal_act", "ordinance", "constitution", "rule", "regulation", "statute"):
        provs = segment_statute(text, doc_type)
        if sum(p.kind not in ("preamble", "schedule") for p in provs) >= 1:
            return provs
        return segment_paragraphs(text, doc_type)
    # Notifications etc.: use the statute splitter when the text clearly carries numbered provisions.
    provs = segment_statute(text, "rule" if doc_type in ("notification", "order") else doc_type)
    if sum(p.kind in ("section", "rule", "regulation") for p in provs) >= 3:
        return provs
    return segment_paragraphs(text, doc_type)
