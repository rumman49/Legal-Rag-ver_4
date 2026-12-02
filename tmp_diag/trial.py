import json, os, sys, tempfile, logging
os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="trial_"))
sys.path.insert(0, "backend"); logging.disable(logging.CRITICAL)
from app.agents.orchestrator import run_multi_agent
from app.api.routes import get_active_retriever
ids = sys.argv[1:]
qs = {q["id"]: q for q in json.load(open("benchmark/answer_questions.json"))}
def boom(a, s, u): raise ConnectionError("no llm")
R = get_active_retriever(); R.retrieve("What is section 103 BNS?", top_k=2)
for i in ids:
    r = run_multi_agent(qs[i]["q"], retriever=R, llm_fn=boom)
    print("==", i, r["status"], "calls", r["llm_calls"], flush=True)
    print("  gold", json.dumps(qs[i]["gold"])[:120]); print("  A:", r["answer"][:500].replace("\n", " | "), flush=True)
    print("  cites", [c["legal_reference"][:50] for c in r["citations"]][:3], "rej", [(x["status"], x["reasons"]) for x in r["rejected_claims"]][:2], flush=True)
