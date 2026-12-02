import json
raw=json.load(open("e2e_http_raw.json",encoding="utf8")); ev=json.load(open("retrieval_eval.json",encoding="utf8")); orc=json.load(open("agent_oracle_results.json",encoding="utf8"))
# MANUAL verdicts written by the auditor after reading the answers against the retrieved text
JUDGE={
"E1":{"agents":"correct but incomplete: states the 2-year imprisonment only; fine (twice the cheque amount) and the proviso conditions are absent","baseline":"correct: quotes the whole provision incl. proviso (a)-(c) and Explanation"},
"E2":{"agents":"correct (3 verified claims, all traceable to s.103/s.104)","baseline":"correct; quotes both sections"},
"E3":{"agents":"partly wrong attribution: 'The Supreme Court held ... within 60 days' is the statutory proviso (s.24 HMA / third proviso s.125 CrPC) quoted in the HEADNOTE, not a holding of the Court; opposing counsel noted the 60-day point as low severity; answer has 1 claim","baseline":"substance plausible (case-specific directions) but format broken: the Short answer is cut mid-sentence ('...Rajnesh v.') and continues under Details"},
"E4":{"agents":"WRONG: no judgment was retrieved; the single verified claim 'Section 125 ... does not explicitly mention wives' is false (s.125(1)(a) names 'his wife'); passed the checker with real quotes; held for human review","baseline":"WRONG: no judgment in the 4 retrieved sources (three of four are state copies of s.125), yet the answer has a 'Supreme Court's Clarification' section with invented holdings; one sentence removed by the repair step, the rest kept"},
"E5":{"agents":"WRONG: retrieval ranked s.105 (culpable homicide not amounting to murder) first; claim describes s.105, not the Exceptions of s.101","baseline":"WRONG: says s.105 'outlines the exceptions' and lists the murder conditions as exceptions; the Exceptions to s.101 were never shown to the model (cut at 1,800 chars)"},
"E6":{"agents":"correct decline","baseline":"correct decline (but spent ~20 s before declining)"},
"E7":{"agents":"correct decline","baseline":"correct decline"}}
out={"note":"Raw responses: e2e_http_raw.json. Verdicts are the auditor's manual reading of each answer against the retrieved text. Live server, qwen2.5 via Ollama, GPU shared with another session's benchmark, so latencies include contention.","questions":[]}
for k,v in raw.items():
    a=v["agents"]["response"] or {}; b=v["baseline"]["response"] or {}
    out["questions"].append({"id":k,"kind":v["kind"],"question":v["question"],
     "baseline":{"latency_s":v["baseline"]["latency_s"],"llm_calls":0 if b.get("documents_count")==0 or b.get("provider")=="verbatim" else 1+int(bool((b.get("verification") or {}).get("repaired"))),
        "retrieved":[{"source_no":c["source_no"],"act_or_case":c["act_name"],"provision":c["provision"],"jurisdiction":c["jurisdiction"],"status":c["status"],"judgment_part":c["judgment_part"],"source_url":c["source_url"],"display_score":c["score"]} for c in b.get("citations",[])],
        "verification":b.get("verification"),"answer":b.get("answer"),"citation_judgement":JUDGE[k]["baseline"]},
     "multi_agent":{"status":a.get("status"),"latency_s":v["agents"]["latency_s"],"llm_calls":a.get("llm_calls"),"llm_seconds":a.get("llm_seconds"),"plan_agents":(a.get("plan") or {}).get("agents"),
        "evidence_retrieved":[{k2:e.get(k2) for k2 in ("id","kind","title","provision","jurisdiction","status","judgment_part","score","source_agent")} for e in a.get("evidence",[])],
        "evidence_items_seen_by_analysis_and_opposing":min(4,len(a.get("evidence",[]))),
        "claims_accepted":a.get("claims"),"claims_rejected":a.get("rejected_claims"),"objections":a.get("objections"),
        "compliance":a.get("compliance"),"answer":a.get("answer"),"citation_judgement":JUDGE[k]["agents"],"review_id":a.get("review_id")}})
out["retrieval_metrics_k4"]=ev["summary"]; out["retrieval_per_question"]=ev["per_question"]
out["agent_oracle_harness"]={"scenarios":orc["scenarios"],"citation_checker_probes":orc["citation_checker_probes"],"generation_context_truncation":orc["generation_context_truncation"]}
out["prompt_budget_tokens"]=json.load(open("prompt_budget.json"))
json.dump(out,open("end_to_end_results.json","w",encoding="utf8"),ensure_ascii=False,indent=1)
print("ok",len(json.dumps(out)))
