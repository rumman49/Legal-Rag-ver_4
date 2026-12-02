"""Retrieval benchmark. Run from repo root:  .venv/Scripts/python.exe benchmark/retrieval_bench.py
Uses data/sample_build unless CORPUS_DIRECTORY/CHROMA_PERSIST_DIRECTORY are already set."""
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("CORPUS_DIRECTORY", str(ROOT / "data" / "sample_build"))
os.environ.setdefault("CHROMA_PERSIST_DIRECTORY", str(ROOT / "data" / "sample_build" / "indexes" / "full" / "chroma"))
sys.path.insert(0, str(ROOT / "backend")); sys.path.insert(0, str(ROOT / "benchmark"))
import logging; logging.disable(logging.CRITICAL)
if "--heldout" in sys.argv:
    from questions_heldout import CASE, PROV, NONE
else:
    from questions import CASE, PROV, NONE
from app.rag.chroma_manager import get_vectorstore
from app.rag.hybrid_retriever import LegalHybridRetriever
r = LegalHybridRetriever(vectorstore=get_vectorstore(), k=10)
K = 4
def name(d): return d.metadata.get("act_name") or d.metadata.get("document_name") or ""
res = {"case": [], "prov": [], "none": []}; fails = []
for q, exp in CASE:
    docs = r.retrieve(q, top_k=K); ok = any(exp.lower() in name(d).lower() for d in docs)
    res["case"].append(ok); (not ok) and fails.append(("case", q, exp, [name(d)[:50] for d in docs]))
for q, (act, sec) in PROV:
    docs = r.retrieve(q, top_k=K)
    ok = any(act.lower() in name(d).lower() and str(d.metadata.get("section_no")) == sec for d in docs)
    res["prov"].append(ok); (not ok) and fails.append(("prov", q, (act, sec), [(name(d)[:30], d.metadata.get("section_no")) for d in docs]))
for q in NONE:
    docs = r.retrieve(q, top_k=K); ok = not docs
    res["none"].append(ok); (not ok) and fails.append(("none", q, "[]", [name(d)[:50] for d in docs]))
tot = ok_tot = 0
for k, v in res.items():
    print(f"{k:5s} {sum(v):3d}/{len(v):3d}  {100*sum(v)/len(v):.0f}%"); tot += len(v); ok_tot += sum(v)
print(f"TOTAL {ok_tot}/{tot} = {100*ok_tot/tot:.1f}%")
for f in fails: print("FAIL", f)
