"""Text cleaning for statutes, gazette notifications, judgments and OCR output.

The wording of the law is never rewritten. The cleaner removes things that are not part of it:
watermarks, page furniture, gazette boilerplate, digital-signature residue, mojibake lines, control
characters, and India Code amendment footnotes (those are returned separately, not thrown away).
"""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List

# ---- whole-line noise ---------------------------------------------------------------------------

WATERMARK_RE = re.compile(
    r"^\s*(?:IndiaCode|India\s*Code|INDIA\s*CODE|indiacode\.(?:gov|nic)\.in.*|"
    r"Indian\s*Kanoon\s*-\s*http\S*|Indian\s*Kanoon|"
    r"Downloaded\s+(?:from|on)\b.*|Printed\s+(?:For|by)\b.*|Licensed\s+to\b.*|"
    r"SCC\s+Online\s+Web\s+Edition.*|Page\s*\d+\s*(?:of|/)\s*\d+|"
    r"-?\s*\d{1,4}\s*-?|\[?\s*\d{1,4}\s*\]?|"            # bare page numbers
    r"(?:www\.)?\S+\.(?:gov|nic)\.in/?\S*)\s*$",
    re.IGNORECASE,
)

GAZETTE_NOISE_RE = re.compile(
    r"^\s*(?:"
    r"REGD\.?\s*No\..*|REGISTERED\s+No\..*|PUBLISHED\s+BY\s+AUTHORITY|EXTRAORDINARY|"
    r"(?:THE\s+)?GAZETTE\s+OF\s+INDIA\s*[:.]?\s*EXTRAORDINARY.*|"
    r"\[?PART\s+II\s*[—–-]+\s*(?:SEC|Section)\.?.*|"
    r"Uploaded\s+by\s+Dte\.?\s+of\s+Printing.*|and\s+Published\s+by\s+the\s+Controller\s+of\s+Publications.*|"
    r"Digitally\s+signed\s+by.*|Signature\s+Not\s+Verified.*|"
    r"Date\s*:\s*\d{4}\.\d{2}\.\d{2}\s+\d{2}:\d{2}:\d{2}.*|"
    r"(?:Reason|Location)\s*:.*|"
    r"\d{3,5}\s*GI/\d{4}.*"
    r")\s*$",
    re.IGNORECASE,
)

DOT_LEADER_RE = re.compile(r"(?:\s*\.){4,}\s*\d*\s*$|(?:\s*…){2,}")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏  ﻿­]")
LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}

# Legacy-font Devanagari rendered through Latin-1 (e.g. "ÉÉ ́ÉiÉ"): Latin-1 supplement / extended letters.
MOJIBAKE_CHARS = re.compile(r"[À-ɏ\u0080-¿]")
DEVANAGARI = re.compile(r"[ऀ-ॿ]")

# India Code amendment footnotes, e.g. "1. Ins. by Act 14 of 2019, s. 2 (w.e.f. 25-7-2019). 2. Subs. by ..."
# "1. Ins. by ..." and the glued form "1Subs. by ..." / "2Ins. by ..."
FOOTNOTE_START_RE = re.compile(
    r"^\s*\d{1,3}(?:\.\s+|\s*(?=(?:Ins|Subs|Omitted|Rep|Added|Renumbered|Inserted|Substituted|The\s+words?|Vide)\b))")
INLINE_FN_TAIL_RE = re.compile(r"\s\d{1,3}\.\s+(?:Ins\.|Subs\.|Omitted\s+by|Rep\.\s+by)\s.*$")
RUNNING_HEADER_RE =re.compile(r"^\((?:Part|Chapter|Sec|Secs|Arts?|Rules?|Sch)\.?\s[^)]{2,120}\)$", re.IGNORECASE)
FOOTNOTE_SIGNAL_RE = re.compile(
    r"(?<![A-Za-z])(?:Ins\.|Subs\.|Omitted\s+by|Rep\.\s+by|Added\s+by|Renumbered|by\s+Act\s+\d+\s+of\s+\d{4}|"
    r"w\.e\.f\.|w\.r\.e\.f\.|vide\s+Notifn|Notifn\.|The\s+words?\s+[\"“].{1,80}[\"”]\s+(?:omitted|ins|subs))",
    re.IGNORECASE,
)
FOOTNOTE_ITEM_RE = re.compile(r"(?:^|\s)(\d{1,3})\.?\s*(.+?)(?=\s+\d{1,3}\.?\s*(?:Ins|Subs|Omitted|Rep|Added|The\s+word|"
                              r"Vide|\d{1,2}(?:st|nd|rd|th)\s)|$)")
SECTION_DASH_RE = re.compile(r"\.\s?[—–]|\.\s?-{1,2}(?=[A-Z(])")
AMENDING_ACT_RE =re.compile(r"\bAct\s+(\d{1,3})\s+of\s+(\d{4})", re.IGNORECASE)

# OCR repairs that cannot change legal meaning.
OCR_FIXES = [
    (re.compile(r"(?m)^\s*l\.\s"), "1. "),                       # "l. Short title" -> "1. Short title"
    (re.compile(r"\((?:l|I)\)"), "(1)"),                          # "(l)" -> "(1)"
    (re.compile(r"(?<=\d)[Oo](?=\d)|(?<=\b[12]\d)[Oo](?=\d\b)"), "0"),  # "2O19" -> "2019"
    (re.compile(r"\s+([,;:])"), r"\1"),                           # "word ," -> "word,"
    (re.compile(r"\.\s*[-–]{1,2}(?=\S)"), ".—"),                  # ".-" / ".--" section dash -> ".—"
    (re.compile(r"[ \t]{2,}"), " "),
]


@dataclass
class CleanResult:
    text: str
    footnotes: List[str] = field(default_factory=list)
    amended_by: List[str] = field(default_factory=list)   # "Act 14 of 2019", deduped, in order
    removed: Dict[str, int] = field(default_factory=Counter)


PUA_RE = re.compile(r"[-]")


def _pua(m: re.Match) -> str:
    """Symbol/Wingdings fonts put ASCII glyphs at U+F020-U+F07E ('\\uf02a' is '*'); other private-use
    code points carry no recoverable text."""
    cp = ord(m.group(0))
    return chr(cp - 0xF000) if 0xF020 <= cp <= 0xF07E else ""


def normalize_unicode(text: str) -> str:
    text = PUA_RE.sub(_pua, text)
    for a, b in LIGATURES.items():
        text = text.replace(a, b)
    text = CONTROL_RE.sub("", text)
    text = unicodedata.normalize("NFC", text)
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").replace(" ", " ")


def is_mojibake(line: str) -> bool:
    s = line.strip()
    if len(s) < 8:
        return False
    return len(MOJIBAKE_CHARS.findall(s)) / len(s) > 0.15


def is_garbage(line: str, aggressive: bool = False) -> bool:
    """Residue lines: mostly symbols; with `aggressive` (raw PDF/OCR text) also 1-2 letter fragment soup."""
    s = line.strip()
    if len(s) < 6 or DEVANAGARI.search(s) or re.search(r"\*\s*\*\s*\*", s):   # "* * *" = omitted text
        return False
    # Rules/dash runs ("SCHEDULE ---------") are layout, not content: judge the rest of the line.
    s = re.sub(r"([-_=.~·•])\1{2,}", " ", s).strip()
    if len(s) < 3:
        return True
    if not aggressive and re.search(r"\b[A-Z]{4,}\b|\b[A-Za-z]*[aeiou][a-z]{3,}\b", s):
        return False                      # a real word survives: keep the line
    alnum = sum(c.isalnum() for c in s)
    if alnum / len(s) < (0.45 if aggressive else 0.3):
        return True
    if not aggressive:
        return False
    # Dotted abbreviations (B.H.M.S., w.e.f., s.) are real text, not fragments.
    words = re.findall(r"[A-Za-z]+", re.sub(r"\b(?:[A-Za-z]{1,3}\.){1,}", " ", s))
    if len(words) >= 5:
        tiny = sum(len(w) <= 2 for w in words) / len(words)
        vowelless = sum(not re.search(r"[aeiouyAEIOUY]", w) and len(w) > 2 for w in words) / len(words)
        if tiny > 0.6 or vowelless > 0.4:
            return True
    return False


def repeated_header_lines(lines: List[str], min_repeats: int = 4) -> set:
    """Short lines that recur many times (running headers like an act's short title on every page)."""
    counts = Counter(l.strip() for l in lines if 3 <= len(l.strip()) <= 90)
    return {l for l, c in counts.items() if c >= min_repeats and not re.match(r"^(?:#|\(|\d+\.)", l)}


def extract_footnotes(lines: List[str], result: CleanResult) -> List[str]:
    """Moves India Code amendment footnote lines out of the body into result.footnotes."""
    kept = []
    for line in lines:
        s = line.strip()
        head = s[:140]
        # A footnote block injected at the end of a body line: "... commits 1. Ins. by Act 27 of 1870, s. 12. 2. ..."
        tail = INLINE_FN_TAIL_RE.search(s)
        if tail and tail.start() > 40 and not FOOTNOTE_START_RE.match(s[:12]):
            result.footnotes.extend(f"{n}. {t.strip()}" for n, t in FOOTNOTE_ITEM_RE.findall(s[tail.start():]))
            result.removed["inline_footnote_tail"] += 1
            line, s = s[:tail.start()].rstrip(), s[:tail.start()].rstrip()
            head = s[:140]
        # A section heading has ".—" ("5. Amendment of section 2.—In section 2 ... by Act 14 of 2019").
        if FOOTNOTE_START_RE.match(s) and FOOTNOTE_SIGNAL_RE.search(s) and not SECTION_DASH_RE.search(head):
            items = [f"{n}. {t.strip()}" for n, t in FOOTNOTE_ITEM_RE.findall(s)] or [s]
            result.footnotes.extend(items)
            result.removed["footnote_lines"] += 1
            continue
        kept.append(line)
    seen = []
    for fn in result.footnotes:
        for no, yr in AMENDING_ACT_RE.findall(fn):
            ref = f"Act {no} of {yr}"
            if ref not in seen:
                seen.append(ref)
    result.amended_by = seen
    return kept


def dehyphenate_and_join(lines: List[str]) -> List[str]:
    """Joins words split across lines ("pro-\\nvided") and soft-wrapped sentence fragments."""
    out: List[str] = []
    for line in lines:
        s = line.rstrip()
        if out and s:
            prev = out[-1]
            if re.search(r"[a-z]-$", prev) and re.match(r"^[a-z]", s):
                out[-1] = prev[:-1] + s
                continue
            # A wrap: previous line ends mid-sentence and this one continues in lowercase.
            if (prev and not prev.startswith("#") and re.search(r"[a-z,;]$", prev)
                    and re.match(r"^[a-z]", s) and not re.match(r"^\(?[a-z]{1,4}\)", s)):
                out[-1] = prev + " " + s.lstrip()
                continue
        out.append(s)
    return out


def _norm_line(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def clean_text(text: str, *, ocr: bool = False, raw_pdf: bool = False, pages: int = 0,
               gazette: bool = True, footnotes: bool = True, title: str = "") -> CleanResult:
    """Cleans one document's body text.

    ocr      : character-level OCR repairs and line re-joining.
    raw_pdf  : text straight from a PDF/OCR (not pre-cleaned): also strip running headers (lines repeated
               on at least half the pages) and fragment-soup lines. Off for India Code .md, whose
               repeated lines are real content (schedule rows).
    """
    result = CleanResult(text="", removed=Counter())
    text = normalize_unicode(text)
    if ocr:
        for pat, rep in OCR_FIXES:
            text = pat.sub(rep, text)

    aggressive = raw_pdf or ocr
    lines = text.split("\n")
    headers = repeated_header_lines(lines, max(4, pages // 2)) if aggressive and pages >= 4 else set()
    # Page headers that repeat the document's own title ("THE CONSTITUTION OF INDIA" on every page). The
    # first occurrence is the real title and is kept.
    title_key = _norm_line(re.sub(r"\(\d{4}\)|\[\d+\]", "", title or ""))
    title_seen = False
    kept: List[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            kept.append("")
            continue
        if len(title_key) >= 10 and _norm_line(s).rstrip("0123456789") == title_key:
            if title_seen:
                result.removed["title_running_header"] += 1
                continue
            title_seen = True
        if RUNNING_HEADER_RE.match(s):
            result.removed["running_header"] += 1
            continue
        if WATERMARK_RE.match(s):
            result.removed["watermark_or_page_no"] += 1
            continue
        if gazette and GAZETTE_NOISE_RE.match(s):
            result.removed["gazette_boilerplate"] += 1
            continue
        if s in headers:
            result.removed["running_header"] += 1
            continue
        if is_mojibake(s):
            result.removed["mojibake"] += 1
            continue
        if is_garbage(s, aggressive) and not s.startswith("|") and not (footnotes and FOOTNOTE_SIGNAL_RE.search(s)):
            result.removed["garbage"] += 1
            continue
        s = DOT_LEADER_RE.sub("", s).rstrip()
        kept.append(s)

    if footnotes:
        kept = extract_footnotes(kept, result)
    if ocr:
        kept = dehyphenate_and_join(kept)

    body = "\n".join(kept)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    result.text = body
    return result


def strip_footnote_markers(text: str) -> str:
    """'4[(a) ...]' -> '[(a) ...]', '2***' -> '***' (amendment brackets stay, footnote numbers go)."""
    text = re.sub(r"(?<![\w\]\)])\d{1,3}(?=\*?\[)", "", text)      # "4[(a)" and "1*[370."
    text = re.sub(r"(?<=\s)\d{1,3}(?=\*{3})", "", text)
    return text


def quality(text: str, vocab: frozenset = frozenset()) -> Dict[str, float]:
    """Cheap quality signals: share of real words, and (when a vocabulary is given) legal-English share."""
    words = re.findall(r"[A-Za-z]{2,}", text)
    if not words:
        return {"words": 0, "wordlike": 0.0, "vocab_share": 0.0}
    wordlike = sum(bool(re.search(r"[aeiouy]", w.lower())) for w in words) / len(words)
    share = (sum(w.lower() in vocab for w in words) / len(words)) if vocab else 1.0
    return {"words": len(words), "wordlike": round(wordlike, 3), "vocab_share": round(share, 3)}
