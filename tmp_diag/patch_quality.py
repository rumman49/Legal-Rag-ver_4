def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


# (a) extractive: rank punishment sentences first when asked, demote illustrations
X = 'backend/app/agents/extractive.py'
sub(X, '''        scored = sorted(range(len(sents)), key=lambda i: (-len(qw & _qwords(sents[i])), i))''',
    '''        asks_pun = bool(_PUNISH_Q.search(question))
        def rank(i):
            s = sents[i]
            bonus = 3 if asks_pun and _PUNISH_S.search(s) else 0
            penalty = 3 if _ILLUSTRATION.search(s) else 0
            return (-(len(qw & _qwords(s)) + bonus - penalty), i)
        scored = sorted(range(len(sents)), key=rank)''')
sub(X, '''_DATE_Q = re.compile(''', '''_PUNISH_Q = re.compile(r"\\b(punish\\w*|sentence|imprisonment|penalt\\w*|fine|jail)\\b", re.I)
_PUNISH_S = re.compile(r"\\b(punished|punishable|imprisonment|fine|death|liable)\\b", re.I)
_ILLUSTRATION = re.compile(r"^(\\(?[a-z]\\)\\s)?(Here|Illustrations?|A |Z |A, |Suppose)|\\bIllustration\\b", re.I)
_DATE_Q = re.compile(''')

# (b) echo claims + (c) objection handling
R = 'backend/app/agents/reasoning.py'
sub(R, '''    def _still_contests_answer(o: Objection) -> bool:''', '''    seen_issues: set = set()

    def _still_contests_answer(o: Objection) -> bool:''')
sub(R, '''        if not rejected:
            return True
        ow = _content_words(o.issue)
        return any(ow and len(ow & _content_words(v.claim.text)) / len(ow) >= 0.5 for v in verified)''', '''        ow = _content_words(o.issue)
        overlaps = any(ow and len(ow & _content_words(v.claim.text)) / len(ow) >= 0.5 for v in verified)
        if _SUPPORT_DISPUTE.search(o.issue) and overlaps:
            return False        # "not supported by the evidence": that is exactly what the deterministic checker decides
        if not rejected:
            return True
        return overlaps''')
sub(R, '''    for o in objections:
        if o.severity == "high" and used_ids & set(o.evidence_ids) and _still_contests_answer(o):
            review.append(f"Unresolved high-severity objection: {o.issue[:160]}")''', '''    for o in objections:
        key = " ".join(o.issue.lower().split())[:120]
        if key in seen_issues:
            continue                                # the same objection repeated per claim counts once
        seen_issues.add(key)
        if o.severity == "high" and used_ids & set(o.evidence_ids) and _still_contests_answer(o):
            review.append(f"Unresolved high-severity objection: {o.issue[:160]}")
        elif o.severity == "high" and used_ids & set(o.evidence_ids):
            flags.append(f"Opposing counsel disputed support for a claim; the citation checker verified it against the "
                         f"source text: {o.issue[:120]}")''')
sub(R, '''_ASKS_PUNISHMENT = re.compile(''', '''_SUPPORT_DISPUTE = re.compile(r"(not supported|unsupported|not (?:in|found in) the (?:evidence|text|source)|does not (?:accurately )?"
                              r"(?:reflect|match|support)|misinterpret|no evidence)", re.I)
_ASKS_PUNISHMENT = re.compile(''')
sub(R, '''    if plan.get("wants_rules") and not any(e.kind == "rule" for e in used):''', '''    from app.agents.research import LANDMARK
    for m in {x.group(0).lower() for x in LANDMARK.finditer(q)}:
        words = [w for w in re.findall(r"[a-z]{3,}", m) if w not in ("right", "privacy", "freedom", "speech", "leading", "cases", "case", "precedent", "precedents")]
        if words and not any(e.kind == "judgment" and all(w in e.title.lower() for w in words) for e in used):
            out.append(f"The judgment named in the question ('{m}') was not itself retrieved; any case-law text above comes "
                       "from other judgments and must not be read as that case's holding.")
    if plan.get("wants_rules") and not any(e.kind == "rule" for e in used):''')

# echo filter in orchestrator
O = 'backend/app/agents/orchestrator.py'
sub(O, '''    meta_ok, _ = verify_claims(''', '''    verified, echoes = _drop_echoes(q, verified)
    rejected = rejected + echoes
    meta_ok, _ = verify_claims(''')
sub(O, '''def _explain(ctx''', '''def _drop_echoes(question: str, verified: List[ClaimVerdict]):
    """A claim that only restates the question adds no legal content; it must not count as a verified answer."""
    from app.agents.verify import _content_words
    qw, keep, drop = _content_words(question), [], []
    for v in verified:
        cw = _content_words(v.claim.text)
        if cw and qw and len(cw & qw) / len(cw) >= 0.8 and len(cw) <= 12:
            drop.append(ClaimVerdict(claim=v.claim, supported=False, status="rejected",
                                     reasons=["restates the question without adding legal content"], coverage=v.coverage))
        else:
            keep.append(v)
    return keep, drop


def _explain(ctx''')
print("ok")
