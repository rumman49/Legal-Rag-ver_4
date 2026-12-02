"""Re-asks the questions affected by R1/R2 against the live server after the fix; writes retrieval_after_fix.json."""
import json, time, urllib.request
Q = {q["id"]: q for q in json.load(open("retrieval_questions.json", encoding="utf8"))["questions"]}
out = {}
def up():
    try: urllib.request.urlopen("http://127.0.0.1:8000/openapi.json", timeout=5); return True
    except Exception: return False
time.sleep(20)
for i in ["Q20", "Q22", "Q34", "Q43", "Q44", "Q21", "Q23", "Q03", "Q35"]:
    while not up(): time.sleep(10)
    body = json.dumps({"query": Q[i]["q"], "style": "short", "session_id": "audit-fix-" + i}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8000/api/ask", data=body, headers={"Content-Type": "application/json"}), timeout=600))
    out[i] = {"q": Q[i]["q"], "docs": r["documents_count"], "retrieved": [(c["act_name"][:40], c["provision"] or c["judgment_part"]) for c in r["citations"]], "answer_head": r["answer"][:300]}
    print(i, out[i]["docs"], out[i]["retrieved"], flush=True)
json.dump(out, open("retrieval_after_fix.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
