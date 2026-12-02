def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


E = 'backend/app/agents/evidence.py'
sub(E, '''def general_mode() -> bool:''', '''def ablated(name: str) -> bool:
    """Ablation switch for controlled experiments: LEXCREW_ABLATE="counterpoint,redundant_research,revision".
    counterpoint: no Opposing Counsel call (and so no revision); redundant_research: only the research agents the question
    needs (legislation, plus case law when judgments are asked for) and the question itself as the only query;
    revision: no second analysis call after objections. Unset in production."""
    return name in {x.strip() for x in os.environ.get("LEXCREW_ABLATE", "").split(",") if x.strip()}


def general_mode() -> bool:''')

R = 'backend/app/agents/research.py'
sub(R, '''    plan["agents"] = [a for a in agents if registry.get_agent(a).enabled]''', '''    from app.agents.evidence import ablated
    if ablated("redundant_research"):
        agents = ["legislation_research"] + (["case_law_research"] if plan["wants_case_law"] else [])
        plan["sub_questions"] = [question]
    plan["agents"] = [a for a in agents if registry.get_agent(a).enabled]''')

O = 'backend/app/agents/orchestrator.py'
sub(O, '''from app.agents.evidence import EvidenceStore, general_mode, sources_block''', '''from app.agents.evidence import EvidenceStore, ablated, general_mode, sources_block''')
sub(O, '''skip_oc = plan["exact_ref"] and not store.of_kind("judgment") or not draft.claims''', '''skip_oc = plan["exact_ref"] and not store.of_kind("judgment") or not draft.claims or ablated("counterpoint")''')
sub(O, '''    if gset.max_revision_cycles >= 1 and any(o.severity in ("medium", "high") for o in objections):''', '''    if gset.max_revision_cycles >= 1 and not ablated("revision") and any(o.severity in ("medium", "high") for o in objections):''')
print("ok")
