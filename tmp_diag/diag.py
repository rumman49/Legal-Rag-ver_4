import json, os, sys, tempfile, logging
os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="diag_"))
sys.path.insert(0, "backend"); logging.disable(logging.CRITICAL)
from app.agents.llm import RunContext
from app.agents.research import supervisor_plan, run_research
from app.api.routes import get_active_retriever
d = json.load(open("benchmark/results/answer_bench_fast.json"))
bad = [r["id"] for r in d["rows"]["agents"] if r["verdict"] != "full"]
qs = {q["id"]: q for q in json.load(open("benchmark/answer_questions.json"))}
R = get_active_retriever(); R.retrieve("What is section 103 BNS?", top_k=2)
for i in bad:
    q = qs[i]["q"]; ctx = RunContext(llm_fn=lambda *a: "")
    plan = supervisor_plan(q, ctx, use_llm=False)
    st = run_research(q, plan, R, ctx)
    base = R.retrieve(q, top_k=4)
    print("\n==", i, qs[i]["category"], q[:90]); print(" gold", json.dumps(qs[i]["gold"])[:160])
    print(" plan", plan["agents"], "exact", plan["exact_ref"], "caselaw", plan["wants_case_law"])
    print(" AGENT ev:", [(e.kind, e.title[:45], e.provision[:25], e.judgment_part) for e in st.items][:5])
    print(" BASE  ev:", [(d.metadata.get("document_type"), (d.metadata.get("act_name") or "")[:45], d.metadata.get("section_no")) for d in base][:5])
