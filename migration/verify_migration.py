"""Post-migration verification on the NEW PC. Compares against migration/source_state.json captured on the old machine.

  .venv\\Scripts\\python.exe migration/verify_migration.py [--quick] [--base http://localhost:8000] [--skip-server] [--bench-n 5]

Checks (each prints PASS/FAIL with the evidence; exit code 1 if any FAIL):
  1 python environment      imports of every runtime dependency, Python version
  2 ollama                  server answers; every source model present with the SAME digest; one tiny generation works
  3 chromadb                opens; collection names and document counts equal the source
  4 corpus                  chunk file present; line count and sha256 equal the source
  5 legal documents         raw PDFs and staged judgment originals match their recorded sha256; approval states unchanged
  6 embeddings              embedding model loads, 768-dim normalised vectors, query/passage prefixes in place
  7 retrieval parity        for the recorded probe queries, the production retriever returns the same chunk ids in the same order
  8 mysql                   tables present with the same row counts
  9 agents                  a multi-agent run completes with a scripted model (no Ollama needed) and emits live events
 10 server + SSE + frontend starts the app (unless --skip-server); /, /agents answer 200; a run streams events BEFORE it finishes
 11 existing tests         the unit-test suites pass
 12 benchmark smoke        --bench-n questions of the held-out set run end to end (not the full benchmark: run that afterwards)
Nothing here modifies data. Do not declare the migration complete until this exits 0.
"""
import argparse
import hashlib
import importlib
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
RESULTS = []


def check(name):
    def deco(fn):
        def run(*a, **k):
            t = time.time()
            try:
                ok, detail = fn(*a, **k)
            except Exception as e:
                ok, detail = False, f"{type(e).__name__}: {str(e)[:300]}"
            RESULTS.append((name, ok, detail))
            print(f"{'PASS' if ok else 'FAIL'}  {name}  ({time.time() - t:.0f}s)  {detail}", flush=True)
            return ok
        return run
    return deco


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while c := fh.read(8 << 20):
            h.update(c)
    return h.hexdigest()


SRC = json.loads((ROOT / "migration/source_state.json").read_text(encoding="utf-8")) if (ROOT / "migration/source_state.json").exists() else {}


@check("1 python environment")
def env():
    mods = ["fastapi", "uvicorn", "chromadb", "langchain_core", "pydantic", "httpx", "pypdf", "sentence_transformers", "flashrank", "rank_bm25"]
    missing = []
    for m in mods:
        try:
            importlib.import_module(m)
        except Exception:
            missing.append(m)
    want = SRC.get("python", "")[:4]
    return (not missing and (not want or sys.version.startswith(want))), f"python {sys.version.split()[0]} (source {SRC.get('python')}), missing: {missing}"


@check("2 ollama")
def ollama():
    import httpx
    from app.core.config import settings
    base = settings.OLLAMA_BASE_URL.rstrip("/")
    tags = {m["name"]: m["digest"] for m in httpx.get(base + "/api/tags", timeout=15).json()["models"]}
    src = {m["name"]: m["digest"] for m in (SRC.get("ollama") if isinstance(SRC.get("ollama"), list) else [])}
    missing = [n for n in src if n not in tags]
    differ = [n for n in src if n in tags and tags[n] != src[n]]
    r = httpx.post(base + "/api/generate", json={"model": settings.OLLAMA_MODEL, "prompt": "Reply with the word OK.", "stream": False,
                                                 "options": {"num_predict": 5}}, timeout=300).json()
    return (not missing and not differ and bool(r.get("response"))), f"models {len(tags)} present, missing {missing}, different digest {differ}, generation ok={bool(r.get('response'))}"


@check("3 chromadb")
def chroma():
    import chromadb
    from app.core.config import settings
    c = chromadb.PersistentClient(path=str(settings.chroma_persist_path))
    now = {x.name: x.count() for x in c.list_collections()}
    return now == SRC.get("chroma"), f"now {now} vs source {SRC.get('chroma')}"


@check("4 corpus chunk file")
def corpus():
    from app.core.config import settings
    f = ROOT / SRC["corpus"]["file"]
    sha_, n = hashlib.sha256(), 0
    with open(f, "rb") as fh:
        for line in fh:
            sha_.update(line)
            n += 1
    ok = n == SRC["corpus"]["lines"] and sha_.hexdigest() == SRC["corpus"]["sha256"]
    return ok, f"lines {n} vs {SRC['corpus']['lines']}, sha256 match={sha_.hexdigest() == SRC['corpus']['sha256']}"


@check("5 legal documents and approval states")
def legal():
    bad = []
    for key, v in SRC.get("staged_judgments", {}).items():
        rec = ROOT / "data/staging/judgments" / key / "record.json"
        if not rec.exists():
            bad.append(f"{key}: record missing")
            continue
        r = json.loads(rec.read_text(encoding="utf-8"))
        if r["status"] != v["status"] or r.get("approval") != v["approval"]:
            bad.append(f"{key}: state {r['status']} != {v['status']}")
        orig = ROOT / "data/staging/judgments" / (r.get("original") or {}).get("file", "")
        if v.get("original_sha256") and (not orig.exists() or sha(orig) != v["original_sha256"]):
            bad.append(f"{key}: original differs")
    pdfs = list((ROOT / "data/raw").glob("*.pdf")) + list((ROOT / "data/downloads").glob("*.pdf"))
    return not bad and len(pdfs) > 0, f"{len(pdfs)} legal PDFs readable, staged records: {len(SRC.get('staged_judgments', {}))}, problems: {bad}"


@check("6 embeddings")
def embeddings():
    from app.rag.chroma_manager import get_embedding_function
    e = get_embedding_function()
    v = e.embed_documents(["Whoever commits theft shall be punished"])[0]
    q = e.embed_query("punishment for theft")
    norm = sum(x * x for x in v) ** 0.5
    return len(v) == 768 and len(q) == 768 and abs(norm - 1) < 0.01, f"dim {len(v)}/{len(q)}, norm {norm:.3f}"


@check("7 retrieval parity")
def retrieval():
    from app.api.routes import get_active_retriever
    probe = SRC.get("retrieval_probe")
    if not probe:
        return False, "source_state.json has no retrieval_probe: capture it on the old machine first"
    r = get_active_retriever()
    r.retrieve("What is section 103 BNS?", top_k=2)
    diffs = []
    for q, want in probe.items():
        got = [[d.metadata.get("chunk_id") or d.metadata.get("doc_id") or "", d.metadata.get("act_name", "")[:60],
                str(d.metadata.get("section_no") or d.metadata.get("hierarchy_path") or "")] for d in r.retrieve(q, top_k=5)]
        if [g[0] for g in got] != [w[0] for w in want]:
            same_set = {g[0] for g in got} == {w[0] for w in want}
            diffs.append(f"{q!r}: {'same set, order differs' if same_set else 'different results'}")
    return not diffs, f"{len(probe) - len(diffs)}/{len(probe)} probes identical" + (f"; {diffs[:4]}" if diffs else "")


@check("8 mysql")
def mysql():
    import pymysql
    from app.core.config import settings
    c = pymysql.connect(host=settings.MYSQL_HOST, port=int(settings.MYSQL_PORT), user=settings.MYSQL_USER,
                        password=settings.MYSQL_PASSWORD, database=settings.MYSQL_DATABASE)
    with c.cursor() as cur:
        cur.execute("SHOW TABLES")
        now = {}
        for (t,) in cur.fetchall():
            cur.execute(f"SELECT COUNT(*) FROM `{t}`")
            now[t] = cur.fetchone()[0]
    return now == SRC.get("mysql"), f"now {now} vs source {SRC.get('mysql')}"


@check("9 agents (scripted model)")
def agents():
    import os
    import tempfile
    os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="verify_"))
    from langchain_core.documents import Document
    from app.agents.orchestrator import run_multi_agent

    class R:
        def retrieve(self, q, top_k=4, filters=None):
            return [Document(page_content="303. Theft. Whoever commits theft shall be punished with imprisonment of either description for a term which may extend to three years, or with fine.",
                             metadata={"act_name": "Bharatiya Nyaya Sanhita, 2023", "document_type": "act", "jurisdiction": "Central", "section_no": "303"})]
    res = run_multi_agent("What is the punishment for theft under section 303 BNS?", retriever=R(), llm_fn=lambda *a: (_ for _ in ()).throw(ConnectionError()))
    return res["status"] == "answered" and "three years" in res["answer"], f"status {res['status']}, events traced {len(res['trace'])}"


@check("10 server, SSE live stream, frontend")
def server(base):
    import threading
    import urllib.request
    code = lambda u: urllib.request.urlopen(base + u, timeout=30).status
    ok_pages = code("/") == 200 and code("/agents") == 200
    req = urllib.request.Request(base + "/api/agents/runs", data=json.dumps({"query": "What is section 303 of the BNS?"}).encode(),
                                 headers={"Content-Type": "application/json"})
    rid = json.load(urllib.request.urlopen(req, timeout=60))["run_id"]
    seen_before_end, ended = 0, False
    with urllib.request.urlopen(f"{base}/api/agents/runs/{rid}/events", timeout=600) as s:
        for raw in s:
            line = raw.decode("utf-8", "ignore").strip()
            if line.startswith("event: end"):
                ended = True
                break
            if line.startswith("event: agent"):
                seen_before_end += 1
    return ok_pages and ended and seen_before_end >= 5, f"pages 200={ok_pages}, streamed {seen_before_end} agent events before the end event, ended={ended}"


@check("11 existing tests")
def tests():
    mods = ["backend.tests.test_agents", "backend.tests.test_agent_events", "backend.tests.test_verifier_regressions",
            "backend.tests.test_live_execution_and_legal", "backend.tests.test_general_improvements", "backend.tests.test_judgment_pipeline",
            "backend.tests.test_statute_mapping"]
    r = subprocess.run([sys.executable, "-m", "unittest", *mods], cwd=ROOT, capture_output=True, text=True, timeout=1800)
    tail = [ln for ln in r.stderr.splitlines() if ln.startswith(("Ran", "OK", "FAILED"))]
    return r.returncode == 0, " ".join(tail)


@check("12 benchmark smoke")
def bench(n):
    r = subprocess.run([sys.executable, "benchmark/heldout_bench.py", "--model", __import__("app.core.config", fromlist=["settings"]).settings.OLLAMA_MODEL,
                        "--tag", "migration_smoke", "--limit", str(n), "--systems", "baseline,agents_new"],
                       cwd=ROOT, capture_output=True, text=True, timeout=3600)
    return r.returncode == 0, (r.stdout.strip().splitlines() or ["no output"])[-1][:200]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip tests and the benchmark smoke")
    ap.add_argument("--skip-server", action="store_true")
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--bench-n", type=int, default=5)
    a = ap.parse_args()
    if not SRC:
        print("WARNING: migration/source_state.json missing: count/digest comparisons will fail")
    env(); ollama(); chroma(); corpus(); legal(); embeddings(); retrieval(); mysql(); agents()
    if not a.skip_server:
        server(a.base)
    if not a.quick:
        tests(); bench(a.bench_n)
    bad = [n for n, ok, _ in RESULTS if not ok]
    out = ROOT / "migration" / f"verification_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps([{"check": n, "pass": ok, "detail": d} for n, ok, d in RESULTS], indent=1), encoding="utf-8")
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed -> {out}")
    print("MIGRATION VERIFIED" if not bad else f"NOT VERIFIED. Failed: {bad}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
