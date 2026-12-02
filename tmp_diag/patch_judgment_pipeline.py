def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


M = 'backend/app/corpus_build/metadata.py'
sub(M, '''def judgment_fields(text: str, given: Optional[Dict] = None) -> Dict:''', '''# JUDIS print-outs (the Supreme Court's own archive, 1950-2000s) open with a labelled block instead of a law-report header:
#   PETITIONER: X  Vs.  RESPONDENT: Y  DATE OF JUDGMENT: 18/12/1996  BENCH: A, B  CITATION: 1978 AIR 597 ...
JUDIS_PARTIES_RE = re.compile(r"PETITIONER:\\s*(.{2,200}?)\\s+V(?:s|ersus)\\.?\\s+RESPONDENT:\\s*(.{2,200}?)\\s+(?:DATE\\s+OF|BENCH|CITATION|ACT:)",
                              re.I | re.S)
JUDIS_BENCH_RE = re.compile(r"\\bBENCH:\\s*(.{3,300}?)\\s*(?:CITATION|CITATOR|ACT:|HEADNOTE|JUDGMENT:|BENCH:|$)", re.I | re.S)
JUDIS_CITATION_RE = re.compile(r"\\bCITATION:\\s*(.{5,200}?)\\s*(?:CITATOR|ACT:|HEADNOTE|JUDGMENT:)", re.I | re.S)
SIGNATURE_DATE_RE = re.compile(r"(?:NEW\\s+DELHI|DELHI|Dated|DATED)[\\s;:,.\\-]*([A-Za-z]{3,9}\\.?\\s+\\d{1,2}(?:st|nd|rd|th)?,?\\s+\\d{4})", re.I)


def judgment_fields(text: str, given: Optional[Dict] = None) -> Dict:''')
# court fallback, parties, bench, citation, signature date -- added right before the final return of judgment_fields
sub(M, '''    for label, rx in OUTCOME_RES:
        if rx.search(tail):
            out["outcome"] = label
            break
    return {k: v for k, v in out.items() if v not in (None, "")}''', '''    # JUDIS-format and signature-line fallbacks: only fill what the generic extraction could not find.
    top = text[:1200]
    if not out.get("court") and re.search(r"SUPREME\\s+COURT\\s+OF\\s+INDIA", top, re.I):
        out["court"], out["court_level"], out["jurisdiction"] = "Supreme Court of India", "supreme_court", "Central"
    jp = JUDIS_PARTIES_RE.search(top)
    if jp and not out.get("case_title") and not given.get("case_title"):
        p1, p2 = party(jp.group(1)), party(jp.group(2))
        if p1 and p2:
            out["petitioner"], out["respondent"], out["case_title"] = p1, p2, f"{p1} v. {p2}"
    if not out.get("judges"):
        jb = JUDIS_BENCH_RE.search(top)
        if jb:
            names = [re.sub(r"\\s+", " ", n).strip(" ,.") for n in re.split(r",|\\bAND\\b|;", jb.group(1)) if len(n.strip(" ,.")) > 2]
            out["judges"] = join(dict.fromkeys(names))
    if not out.get("citation"):
        jc = JUDIS_CITATION_RE.search(top)
        if jc:
            out["citation"] = re.sub(r"\\s+", " ", jc.group(1)).strip()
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
    return {k: v for k, v in out.items() if v not in (None, "")}''')

S = 'backend/app/corpus_build/segmenter.py'
sub(S, '''def _segment_judgment_body(text: str, roles_from: int = 0) -> List[Provision]:''', '''def _sentence_blocks(text: str, target: int = 1200) -> List[str]:
    """Splits a long run of text into ~target-char pieces at sentence ends. Used only where the source has no usable paragraph
    structure (older, unnumbered or multi-opinion judgments), so that one giant block is not indexed as a single 'paragraph'."""
    flat = re.sub(r"\\s+", " ", text).strip()
    out, start = [], 0
    while start < len(flat):
        end = min(start + target, len(flat))
        if end < len(flat):
            cut = max(flat.rfind(". ", start + target // 2, start + int(target * 1.5)), flat.rfind("? ", start + target // 2, end))
            end = cut + 1 if cut > start else min(start + int(target * 1.5), len(flat))
        out.append(flat[start:end].strip())
        start = end
    return [b for b in out if b]


def _segment_judgment_body(text: str, roles_from: int = 0) -> List[Provision]:''')
sub(S, '''    else:
        blocks = [b.strip() for b in re.split(r"\\n\\s*\\n", text) if b.strip()]
        if blocks:
            out.append(Provision(kind="header", heading="Case header", text=blocks[0], extra={"role": "header"}))
        for n, b in enumerate(blocks[1:], 1):
            out.append(Provision(kind="para", number=str(n), text=b))''', '''    else:
        blocks = [b.strip() for b in re.split(r"\\n\\s*\\n", text) if b.strip()]
        if blocks and len(blocks[0]) > 2500:
            # No blank lines: the "first block" is really the whole text. Keep only the opening as the header.
            flat = re.sub(r"\\s+", " ", blocks[0])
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
                out.append(Provision(kind="para", number=f"S{n}" if len(b) > 3500 or len(blocks) < 4 else str(n), text=piece))''')
print("ok")
