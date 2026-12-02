"""Runs the ten topic questions through the REAL running server (POST /api/agents/runs) and records what happened:
status, event types seen, whether token progress was streamed, claim audit and answer. Nothing is mocked.

  python benchmark/live_topics.py [--base http://localhost:8000] [--out benchmark/results/multiagent_fix_2026-12-02/live_topics.json]
"""
import argparse
import json
import time
import urllib.request

TOPICS = {
    "bns_theft": "What is the punishment for theft under section 303 of the BNS?",
    "puttaswamy_privacy": "What did the Supreme Court hold in Puttaswamy about the right to privacy?",
    "article19_speech": "Which Supreme Court judgments explain freedom of speech under Article 19?",
    "bank_fraud_cbt": "A bank employee misappropriated customer deposits. What is criminal breach of trust under the BNS?",
    "pmla": "How does the Prevention of Money Laundering Act apply to proceeds of a bank fraud?",
    "private_defence": "When does the right of private defence extend to causing death under the BNS?",
    "false_arrest_bribery": "Police arrested me without a reason and asked for a bribe, what are my remedies?",
    "dk_basu": "What are the D.K. Basu guidelines on arrest?",
    "arnesh_kumar": "What did Arnesh Kumar say about unnecessary arrest?",
    "personal_liberty": "How does Article 21 protect personal liberty?",
}


def call(base, path, body=None, timeout=60):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--out", default="benchmark/results/multiagent_fix_2026-12-02/live_topics.json")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    out = {}
    for key, q in TOPICS.items():
        if a.only and key not in a.only.split(","):
            continue
        t0 = time.time()
        rid = call(a.base, "/api/agents/runs", {"query": q})["run_id"]
        run = {}
        while time.time() - t0 < 600:
            run = call(a.base, f"/api/agents/runs/{rid}?after=0")
            if run.get("status") in ("completed", "declined", "failed", "awaiting_review"):
                break
            time.sleep(3)
        res = run.get("result") or {}
        evs = run.get("events", [])
        types = sorted({e["event_type"] for e in evs})
        out[key] = {"question": q, "run_id": rid, "status": run.get("status"), "seconds": round(time.time() - t0, 1),
                    "llm_calls": res.get("llm_calls"), "event_types": types, "events": len(evs),
                    "token_events": sum(e["event_type"] == "model_token" for e in evs),
                    "agents_started": [e["agent_id"] for e in evs if e["event_type"] == "started"],
                    "claim_audit": [{k: c[k] for k in ("status", "basis", "coverage", "text")} for c in res.get("claim_audit", [])][:8],
                    "rejected": [{"text": c["text"][:140], "reasons": c["reasons"]} for c in res.get("rejected_claims", [])][:5],
                    "compliance_flags": (res.get("compliance") or {}).get("flags", [])[:6],
                    "review_reasons": (res.get("compliance") or {}).get("review_reasons", []),
                    "citations": [c.get("legal_reference", "")[:90] for c in res.get("citations", [])][:6],
                    "answer": (res.get("answer") or "")[:900]}
        print(key, out[key]["status"], out[key]["seconds"], "s", "tokens-events", out[key]["token_events"], flush=True)
        json.dump(out, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
