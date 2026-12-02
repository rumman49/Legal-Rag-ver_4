"""End-to-end run of a small question set through the LIVE pipelines: multi-agent (/api/agents/ask) and baseline (/api/ask, detailed).
Stores raw responses; nothing is edited. Sequential, resumable. Review tasks the agents create stay PENDING (never closed here)."""
import json, os, sys, time, urllib.request
E2E = [
 {"id": "E1", "kind": "direct_legislation", "q": "What is the punishment for dishonour of a cheque under section 138 of the Negotiable Instruments Act?"},
 {"id": "E2", "kind": "multi_section", "q": "Explain sections 103 and 104 of the BNS"},
 {"id": "E3", "kind": "judgment", "q": "What did the Supreme Court decide in Rajnesh v. Neha about interim maintenance?"},
 {"id": "E4", "kind": "legislation_and_case_law", "q": "Is a wife entitled to interim maintenance under section 125 CrPC and what did the Supreme Court say about it?"},
 {"id": "E5", "kind": "exception_proviso", "q": "What are the exceptions under which culpable homicide is not murder in the BNS?"},
 {"id": "E6", "kind": "insufficient_evidence", "q": "What is the capital gains tax rate on cryptocurrency in India for the year 2030?"},
 {"id": "E7", "kind": "insufficient_evidence_nonexistent_provision", "q": "What does section 999 of the BNS say?"},
]
RAW = "e2e_http_raw.json"
out = json.load(open(RAW, encoding="utf8")) if os.path.exists(RAW) else {}


def post(path, body, timeout=1200):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t = time.time()
    try:
        return json.load(urllib.request.urlopen(req, timeout=timeout)), None, round(time.time() - t, 2)
    except Exception as e:
        return None, repr(e), round(time.time() - t, 2)


def get(path):
    return json.load(urllib.request.urlopen("http://127.0.0.1:8000" + path, timeout=60))


for e in E2E:
    rec = out.setdefault(e["id"], {"kind": e["kind"], "question": e["q"]})
    if "agents" not in rec or not rec["agents"].get("response"):
        r, err, dt = post("/api/agents/ask", {"query": e["q"]})
        rec["agents"] = {"latency_s": dt, "error": err, "response": r}
        if r and r.get("run_id"):
            try:
                rec["agents"]["run_events"] = get("/api/agents/runs/%s" % r["run_id"])
            except Exception as ex:
                rec["agents"]["run_events_error"] = repr(ex)
        print(e["id"], "agents", dt, (r or {}).get("status"), err or "", flush=True)
        json.dump(out, open(RAW, "w", encoding="utf8"), ensure_ascii=False, indent=1)
    if "baseline" not in rec or not rec["baseline"].get("response"):
        r, err, dt = post("/api/ask", {"query": e["q"], "style": "detailed", "session_id": "audit-e2e-" + e["id"]})
        rec["baseline"] = {"latency_s": dt, "error": err, "response": r}
        print(e["id"], "baseline", dt, (r or {}).get("provider"), err or "", flush=True)
        json.dump(out, open(RAW, "w", encoding="utf8"), ensure_ascii=False, indent=1)
