def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:80])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


O = 'backend/app/agents/orchestrator.py'
sub(O, '''from app.agents.extractive import extractive_claims, metadata_claims, scope_gate''', '''from app.agents.extractive import extractive_claims, metadata_claims, scope_gate
from app.agents.final_validation import check_answer_text, validate_final_claims''')
sub(O, '''    retriever = retriever or _retriever()
    store = run_research(q, plan, retriever, ctx)''', '''    ctx.max_calls = ctx.llm_calls + plan["budget"]["max_llm_calls"]           # Nexus budget for the stages after planning
    ctx.deadline = t0 + plan["budget"]["deadline_s"]
    retriever = retriever or _retriever()
    store = run_research(q, plan, retriever, ctx)''')
sub(O, '''    gaps = []
    if "case_law_research" in plan["agents"] and not store.of_kind("judgment"):''', '''    gaps = [f"Research agent {ag} failed ({str(err)[:80]}); the evidence may be incomplete." for ag, err in getattr(store, "failures", [])]
    if "case_law_research" in plan["agents"] and not store.of_kind("judgment"):''')
# Counterpoint skip reasons (the old message always claimed "exact provision lookup")
sub(O, '''    skip_oc = plan["exact_ref"] and not store.of_kind("judgment") or not draft.claims or ablated("counterpoint")
    if skip_oc:
        ctx.step("opposing_counsel", "skipped", 0, reason="exact provision lookup")
        ctx.emit("opposing_counsel", "skipped", "skipped", "Skipped: an exact provision lookup has nothing to contest")''', '''    skip_reason = ("an exact provision lookup has nothing to contest" if plan["exact_ref"] and not store.of_kind("judgment")
                   else "there are no draft claims to contest" if not draft.claims
                   else "disabled for this experiment" if ablated("counterpoint")
                   else "the model-call budget or run deadline was reached" if not ctx.can_call() else "")
    if skip_reason:
        ctx.step("opposing_counsel", "skipped", 0, reason=skip_reason)
        ctx.emit("opposing_counsel", "skipped", "skipped", f"Skipped: {skip_reason}")''')
sub(O, '''    if gset.max_revision_cycles >= 1 and not ablated("revision") and any(o.severity in ("medium", "high") for o in objections):''', '''    if gset.max_revision_cycles >= 1 and not ablated("revision") and ctx.can_call() and any(o.severity in ("medium", "high") for o in objections):''')
sub(O, '''            ok0, bad0 = verify_claims(draft.claims, store.items)
            ok1, bad1 = verify_claims(revised.claims, store.items)''', '''            ok0, bad0 = verify_claims(draft.claims, store.items, q)
            ok1, bad1 = verify_claims(revised.claims, store.items, q)''')
sub(O, '''    verified, rejected = verify_claims(claims, store.items)
    verified, echoes = _drop_echoes(q, verified)''', '''    for i, c in enumerate(claims, 1):                      # stable claim ids from here to the final audit
        c.claim_id = c.claim_id or f"C{i}"
    verified, rejected = verify_claims(claims, store.items, q)
    verified, echoes = _drop_echoes(q, verified)''')
sub(O, '''    meta_ok, _ = verify_claims(metadata_claims(q, store.top(8)), store.items)   # recorded date/citation asked for''', '''    mclaims = metadata_claims(q, store.top(8))
    for i, c in enumerate(mclaims, 1):
        c.claim_id = f"M{i}"
    meta_ok, _ = verify_claims(mclaims, store.items, q)   # recorded date/citation asked for''')
sub(O, '''        fb_ok, fb_bad = verify_claims(extractive_claims(q, store.top(PROMPT_ITEMS_FALLBACK)), store.items)''', '''        xclaims = extractive_claims(q, store.top(PROMPT_ITEMS_FALLBACK))
        for i, c in enumerate(xclaims, 1):
            c.claim_id = c.claim_id or f"X{i}"
        fb_ok, fb_bad = verify_claims(xclaims, store.items, q)''')
sub(O, '''    ctx.step("citation_checker", "ok", (time.time() - t2) * 1000, verified=len(verified), rejected=len(rejected))
    by_id = store.by_id()''', '''    verified, final_violations = validate_final_claims(verified, rejected, store.items, q)     # last deterministic gate
    ctx.step("citation_checker", "ok", (time.time() - t2) * 1000, verified=len(verified), rejected=len(rejected),
             final_violations=len(final_violations))
    by_id = store.by_id()''')
sub(O, '''    base["claims"] = [{"text": v.claim.text, "evidence_ids": v.claim.evidence_ids, "quote": v.claim.quote} for v in verified]''', '''    base["claims"] = [{"claim_id": v.claim_id or v.claim.claim_id, "text": v.claim.text, "evidence_ids": v.claim.evidence_ids,
                       "quote": v.claim.quote, "confidence": v.claim.confidence, "uncertainty": v.claim.uncertainty} for v in verified]''')
sub(O, '''    base["claim_audit"] = [{"text": v.claim.text, "status": v.status, "basis": v.basis, "coverage": v.coverage,
                            "evidence_ids": v.evidence_ids or v.claim.evidence_ids, "reasons": v.reasons}
                           for v in verified + rejected]''', '''    base["claim_audit"] = [{"claim_id": v.claim_id or v.claim.claim_id, "text": v.claim.text, "status": v.status, "basis": v.basis,
                            "coverage": v.coverage, "evidence_ids": v.evidence_ids or v.claim.evidence_ids, "reasons": v.reasons,
                            "sources": v.sources, "model_confidence": v.claim.confidence, "model_uncertainty": v.claim.uncertainty}
                           for v in verified + rejected]
    base["final_validation"] = {"violations": list(final_violations)}''')
sub(O, '''    if general_mode() and used:
        answer += "\\n\\n" + sources_block(used)''', '''    if general_mode() and used:
        answer += "\\n\\n" + sources_block(used)
    answer, tag_violations = check_answer_text(answer, verified)
    base["final_validation"]["violations"] += tag_violations
    base["final_validation"]["ok"] = not base["final_validation"]["violations"]
    if base["final_validation"]["violations"]:
        ctx.emit("citation_checker", "verification_completed", "working", "Final validation removed unverifiable content",
                 stage="final", output_summary="; ".join(base["final_validation"]["violations"])[:300])''')
print("part 3 ok")
