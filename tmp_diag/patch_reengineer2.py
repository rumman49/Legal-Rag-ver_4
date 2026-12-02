def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:80])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


A = 'backend/app/agents/'

# ---------------- verify.py: relevance gate (judgments), named-case identity, provenance, question argument ----------------
sub(A + 'verify.py', '''def _attribution_problems(claim: Claim, evidence: List[EvidenceItem]) -> List[str]:''', '''_SUBJECT = re.compile(r"\\b([A-Z][a-z]{2,}(?:\\s+[A-Z][a-z.]+){1,3})\\s+(?:observed|held|ruled|laid down|stated|noted|said|reasoned|concluded)\\b")
_NOT_A_CASE = {"court", "tribunal", "bench", "parliament", "legislature", "government", "judge", "justice", "committee", "commission",
               "supreme", "high", "apex", "constitution", "state", "union", "authority", "magistrate"}
_GENERIC_Q = {"suprem", "court", "judgm", "held", "hold", "case", "cases", "law", "legal", "india", "indian", "what", "does", "expla",
              "about", "state", "union", "matte", "under", "which", "decis", "decid", "says", "tell", "said", "explain"}


def _case_identity_problems(claim: Claim, evidence: List[EvidenceItem]) -> List[str]:
    """A claim that names a person or case as the author of a holding ("Arnesh Kumar observed ...") must rest on a judgment whose
    own title carries that name; a later judgment that merely quotes it is not that case."""
    judg = [e for e in evidence if e.kind == "judgment"]
    if not judg:
        return []
    out = []
    for m in _SUBJECT.finditer(claim.text):
        toks = re.findall(r"[a-z]{3,}", m.group(1).lower())
        if not toks or any(t in _NOT_A_CASE for t in toks):
            continue
        if not any(all(t in e.title.lower() for t in toks) for e in judg):
            out.append(f"'{m.group(1)}' is named as the source of a holding but the cited judgment is "
                       f"{'; '.join(sorted({e.title for e in judg}))[:140]}")
    return out


def _relevance_problem(claim: Claim, question: str, cited: List[EvidenceItem]) -> Optional[str]:
    """Support is not relevance: a judgment paragraph can be quoted accurately and still not answer the question asked.
    Judgment-based claims must share at least one distinctive term with the question."""
    if not question or not any(e.kind == "judgment" for e in cited):
        return None
    qw = _content_words(question) - _GENERIC_Q
    if len(qw) < 2:
        return None
    return None if qw & _content_words(claim.text) else "claim does not address the question (shares no distinctive term with it)"


def _attribution_problems(claim: Claim, evidence: List[EvidenceItem]) -> List[str]:''')
sub(A + 'verify.py', '''    from app.rag.legal_refs import extract_references
    out: List[str] = []''', '''    from app.rag.legal_refs import extract_references
    out: List[str] = _case_identity_problems(claim, evidence)''')
sub(A + 'verify.py', '''def check_claim(claim: Claim, ev: Dict[str, EvidenceItem], pool: Optional[List[EvidenceItem]] = None) -> ClaimVerdict:''', '''def check_claim(claim: Claim, ev: Dict[str, EvidenceItem], pool: Optional[List[EvidenceItem]] = None,
                question: str = "") -> ClaimVerdict:''')
sub(A + 'verify.py', '''    def verdict(status, basis=(), cov=0.0, ids=None):
        return ClaimVerdict(claim=claim, supported=status == "verified", reasons=reasons, status=status,
                            basis=list(basis), coverage=round(cov, 2), evidence_ids=list(ids or []))''', '''    def verdict(status, basis=(), cov=0.0, ids=None):
        from app.agents.evidence import provenance
        used_ids = list(ids or [])
        return ClaimVerdict(claim=claim, claim_id=claim.claim_id, supported=status == "verified", reasons=reasons, status=status,
                            basis=list(basis), coverage=round(cov, 2), evidence_ids=used_ids,
                            sources=[provenance(ev[i]) for i in dict.fromkeys(used_ids) if i in ev])''')
sub(A + 'verify.py', '''    if not quote_ok and len(norm(claim.quote)) >= MIN_QUOTE_WORDS:''', '''    off_topic = _relevance_problem(claim, question, cited)
    if off_topic:
        reasons.append(off_topic)
        return verdict("needs_check", ["off-topic"], cov)
    if not quote_ok and len(norm(claim.quote)) >= MIN_QUOTE_WORDS:''')
sub(A + 'verify.py', '''def verify_claims(claims: List[Claim], evidence: List[EvidenceItem]) -> Tuple[List[ClaimVerdict], List[ClaimVerdict]]:''', '''def verify_claims(claims: List[Claim], evidence: List[EvidenceItem], question: str = "") -> Tuple[List[ClaimVerdict], List[ClaimVerdict]]:''')
sub(A + 'verify.py', '''        v = check_claim(c, ev, evidence)''', '''        v = check_claim(c, ev, evidence, question)''')

# ClaimVerdict needs claim_id
sub(A + 'schemas.py', '''    claim: Claim
    supported: bool''', '''    claim: Claim
    claim_id: str = ""
    supported: bool''')

# ---------------- reasoning.py: Counterpoint objections must carry a verifiable quote; claim ids in prompts ----------------
sub(A + 'reasoning.py', '''    valid = {e.id for e in store.items}
    # An objection may only point at evidence that exists; unknown ids are dropped, not trusted.
    return [Objection(issue=o.issue[:400], severity=o.severity, evidence_ids=[i for i in o.evidence_ids if i in valid])
            for o in out.objections if o.issue.strip()][:6]''', '''    by = {e.id: e for e in store.items}
    result = []
    # An objection may only point at evidence that exists (unknown ids are dropped, not trusted) AND must quote the evidence it
    # relies on. Without a quote that matches the cited text, the objection is kept as a low-severity note: it cannot hold an answer.
    for o in out.objections:
        if not o.issue.strip():
            continue
        ids = [i for i in o.evidence_ids if i in by]
        pool = [by[i] for i in ids] or list(by.values())
        backed = bool(o.quote.strip()) and any(match_quote(o.quote, e.text)[0] for e in pool)
        result.append(Objection(issue=(o.issue if backed else "(no verifiable evidence quote) " + o.issue)[:400],
                                severity=o.severity if backed else "low", evidence_ids=ids, quote=o.quote if backed else ""))
    return result[:6]''')
sub(A + 'reasoning.py', '''from app.agents.verify import numbers''', '''from app.agents.verify import match_quote, numbers''')
sub(A + 'reasoning.py', '''    out, _ = call_agent(ctx, "legal_analysis", user, AnalysisOutput)
    return out''', '''    out, _ = call_agent(ctx, "legal_analysis", user, AnalysisOutput, essential=prior is None)   # the first analysis is never budget-limited
    return out''')

# registry: Counterpoint prompt now requires a quote
sub(A + 'registry.py', '''"evidence_ids": ["E2"]}]} (empty list if none). ''', '''"evidence_ids": ["E2"], "quote": "words copied word-for-word from that evidence (at least 6 words) that show the problem"}]} (empty list if none). An objection without a verbatim quote is ignored, so raise only objections you can quote. ''')
print("part 2 ok")
