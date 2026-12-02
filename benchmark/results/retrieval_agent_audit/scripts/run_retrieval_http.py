"""Sends the labelled questions to the LIVE server's /api/ask (production retrieval depth, top_k=4) and stores raw responses.
Read-only on the corpus. Each question uses its own session id (audit-ret-Qnn) so chat history cannot leak between questions.
Resumable: questions already stored are skipped; waits for the server to come up (another session restarts it)."""
import json, os, sys, time, urllib.request
Q = json.load(open("retrieval_questions.json", encoding="utf8"))["questions"]
RAW = "retrieval_http_raw.json"
out = json.load(open(RAW, encoding="utf8")) if os.path.exists(RAW) else {}


def up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/openapi.json", timeout=5); return True
    except Exception:
        return False


for q in Q:
    if q["id"] in out and out[q["id"]].get("response"):
        continue
    while not up():
        time.sleep(15)
    body = json.dumps({"query": q["q"], "style": "short", "session_id": "audit-ret-" + q["id"]}).encode()
    req = urllib.request.Request("http://127.0.0.1:8000/api/ask", data=body, headers={"Content-Type": "application/json"})
    t = time.time()
    try:
        r = json.load(urllib.request.urlopen(req, timeout=600)); err = None
    except Exception as e:
        r, err = None, repr(e)
    out[q["id"]] = {"latency_s": round(time.time() - t, 2), "error": err, "response": r}
    print(q["id"], round(time.time() - t, 1), "docs", (r or {}).get("documents_count"), err or "", flush=True)
    json.dump(out, open(RAW, "w", encoding="utf8"), ensure_ascii=False, indent=1)
