"""Keeps the full corpus + BM25 loaded and runs benchmark jobs without reloading it.
Start once:  .venv/Scripts/python.exe benchmark/bench_worker.py
Submit:      write JSON {"out": "path", "questions": "benchmark/full_questions.json", "n": 0, "types": "", "env": {"LEGAL_MIN_SCORE": "0.2"}}
             to  benchmark/jobs/<name>.json   (result goes to "out"; the job file is deleted)."""
import os, sys, json, time, importlib, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
os.environ["CORPUS_DIRECTORY"] = str(ROOT / "data/build_full")
os.environ["CHROMA_PERSIST_DIRECTORY"] = str(ROOT / "data/build_full/indexes/full/chroma")
sys.path.insert(0, str(ROOT / "backend"))
import logging; logging.disable(logging.CRITICAL)
JOBS = ROOT / "benchmark/jobs"; JOBS.mkdir(exist_ok=True)
from app.rag.chroma_manager import get_vectorstore
from app.rag.corpus_store import get_corpus_store
from app.rag.bm25_index import get_bm25_index
t0 = time.time(); get_corpus_store(); get_bm25_index(); get_vectorstore()
print(f"loaded in {time.time()-t0:.0f}s", flush=True)
norm = lambda s: "".join(c for c in (s or "").lower() if c.isalnum())
def hit(kind, it, d):
    m = d.metadata
    if kind == "lay":
        name = (m.get("act_name") or "").lower()
        return m.get("document_type") != "judgment" and any(a in name for a in it["acts"])
    if kind.startswith("prov"):
        return norm(m.get("act_name")) == norm(it["act"]) and str(m.get("section_no")) == it["sec"]
    return m.get("doc_id") == it["doc_id"] or norm(m.get("act_name")) == norm(it["title"]) or norm(m.get("document_name")) == norm(it["title"])
def run(job):
    for k, v in job.get("env", {}).items(): os.environ[k] = v
    import app.rag.strategies, app.rag.reranker, app.rag.hybrid_retriever
    for mod in (app.rag.strategies, app.rag.reranker, app.rag.hybrid_retriever):
        importlib.reload(mod)
    from app.rag.hybrid_retriever import LegalHybridRetriever
    r = LegalHybridRetriever(vectorstore=get_vectorstore(), k=10)
    Q = json.loads((ROOT / job["questions"]).read_text(encoding="utf-8")); K = 4
    out, rows, fails, tot_t = [], [], [], 0
    for kind, items in Q.items():
        if job.get("types") and kind not in job["types"].split(","): continue
        ranks = []
        for it in (items[:job["n"]] if job.get("n") else items):
            q = it if kind == "none" else it["q"]
            t = time.time(); docs = r.retrieve(q, top_k=K); tot_t += time.time() - t
            top = docs[:K]
            if kind == "none": rk = 1 if not docs else 0
            else: rk = next((1 / (i + 1) for i, d in enumerate(top) if hit(kind, it, d)), 0)
            ranks.append(rk)
            sc = [d.metadata.get("legal_score") for d in docs[:2]]
            if rk == 0: fails.append((kind, q[:100], [(d.metadata.get("act_name") or "")[:32] + "|" + str(d.metadata.get("section_no") or d.metadata.get("judgment_role")) for d in top[:3]], sc))
            if job.get("scores"): out.append((kind, rk, [d.metadata.get("legal_score") for d in docs[:1]], q[:60]))
        rows.append((kind, len(ranks), sum(1 for x in ranks if x) / len(ranks), sum(ranks) / len(ranks)))
    n = sum(x[1] for x in rows)
    lines = [f"{k:11s} n={c:3d} hit@{K}={100*h:5.1f}% MRR={m:.2f}" for k, c, h, m in rows]
    lines.append(f"OVERALL hit@{K} = {100*sum(c*h for _, c, h, _ in rows)/n:.1f}%   avg {tot_t/n:.1f}s/query")
    lines += [f"FAIL {f}" for f in fails]
    if job.get("scores"): lines += [f"SCORE {o}" for o in out]
    return "\n".join(lines)
while True:
    for jf in sorted(JOBS.glob("*.json")):
        try:
            job = json.loads(jf.read_text(encoding="utf-8")); jf.unlink()
        except FileNotFoundError:
            continue
        try:
            res = run(job)
        except Exception:
            res = "ERROR: " + traceback.format_exc()
        op = Path(job["out"]); op.parent.mkdir(parents=True, exist_ok=True); op.write_text(res, encoding="utf-8")
        print("job done", flush=True)
    time.sleep(2)
