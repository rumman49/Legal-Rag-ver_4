def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


R = 'backend/app/agents/research.py'
sub(R, '''        "question": question, "language": detect_query_language(question),''', '''        "question": question, "language": detect_query_language(question),
        "old_law_refs": [(r["act_needle"], str(r["section_no"])) for r in refs
                         if r.get("act_needle") and r.get("section_no")
                         and re.search(r"indian penal code|criminal procedure|evidence act", str(r["act_needle"]), re.I)],''')

O = 'backend/app/agents/orchestrator.py'
sub(O, '''    mapping_ok = False''', '''    mapping_ok, mapping_notes = False, []
    if plan.get("old_law_refs"):
        from app.rag.statute_mapping import old_law_refs_verified
        mapping_ok, mapping_notes = old_law_refs_verified(plan["old_law_refs"])''')
sub(O, '''status_issues(used),
                          detect_conflicts(used, set(plan["states"])), gaps, mapping_ok, amendment_note(used))''', '''status_issues(used),
                          detect_conflicts(used, set(plan["states"])), gaps + mapping_notes, mapping_ok, amendment_note(used))''')
print("ok")
