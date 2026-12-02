"""Full-build retrieval benchmark. .venv/Scripts/python.exe benchmark/full_bench.py [--n 20] [--types prov_exact,case_name]
Uses data/build_full. Gold: act+section, or doc_id for judgments. Metrics: hit@4 and MRR per type."""
import os, sys, json, time, argparse
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
os.environ["CORPUS_DIRECTORY"] = str(ROOT / "data/build_full")
os.environ["CHROMA_PERSIST_DIRECTORY"] = str(ROOT / "data/build_full/indexes/full/chroma")
sys.path.insert(0, str(ROOT / "backend"))
import logging; logging.disable(logging.CRITICAL)
ap = argparse.ArgumentParser(); ap.add_argument("--n", type=int, default=0); ap.add_argument("--types", default="")
a = ap.parse_args()
Q = json.loads((ROOT / "benchmark/full_questions.json").read_text(encoding="utf-8"))
from app.rag.chroma_manager import get_vectorstore
from app.rag.hybrid_retriever import LegalHybridRetriever
t0 = time.time(); r = LegalHybridRetriever(vectorstore=get_vectorstore(), k=10); print(f"load {time.time()-t0:.0f}s", flush=True)
K = 4
norm = lambda s: "".join(c for c in (s or "").lower() if c.isalnum())
def hit(kind, item, d):
    m = d.metadata
    if kind.startswith("prov"):
        return norm(m.get("act_name")) == norm(item["act"]) and str(m.get("section_no")) == item["sec"]
    return m.get("doc_id") == item["doc_id"] or norm(m.get("act_name")) == norm(item["title"]) or norm(m.get("document_name")) == norm(item["title"])
rows = []; fails = []
for kind, items in Q.items():
    if a.types and kind not in a.types.split(","): continue
    ranks = []
    for it in (items[:a.n] if a.n else items):
        q = it if kind == "none" else it["q"]
        t = time.time(); docs = r.retrieve(q, top_k=K)[:K]; dt = time.time() - t
        if kind == "none": rk = 1 if not docs else 0
        else:
            rk = next((1 / (i + 1) for i, d in enumerate(docs) if hit(kind, it, d)), 0)
        ranks.append(rk)
        if rk == 0: fails.append((kind, q[:110], [(d.metadata.get("act_name") or "")[:40] + "|" + str(d.metadata.get("section_no") or d.metadata.get("judgment_role")) for d in docs][:4], round(dt, 1)))
    rows.append((kind, len(ranks), sum(1 for x in ranks if x) / len(ranks), sum(ranks) / len(ranks)))
tot = sum(n * h for _, n, h, _ in rows) / sum(n for _, n, _, _ in rows)
for k, n, h, m in rows: print(f"{k:11s} n={n:3d}  hit@{K}={100*h:5.1f}%  MRR={m:.2f}")
print(f"OVERALL hit@{K} = {100*tot:.1f}%")
for f in fails: print("FAIL", f)
