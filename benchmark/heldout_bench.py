"""Held-out generalisation benchmark: baseline vs agents-old (LEXCREW_GENERAL=0) vs agents-new, same model/settings/scorer.

Questions: the part of the frozen 85-question set (benchmark/answer_questions.json, gold derived mechanically from the corpus
before any system was run) that was NEVER run or tuned on in this work: punishment items 10-29, judgment citation items (jd-cit-*),
lay items 10-19. Refusal items are excluded (several were used as examples while building the scope gate).

  python benchmark/heldout_bench.py --model qwen2.5:3b --tag heldout
Retrieval metrics (recall@4 / precision@4) are computed from the shared retriever against the same mechanical gold.
Not measured (no independently verified gold exists): legal reasoning accuracy, answer completeness.
"""
import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmark"))
import answer_bench as ab  # noqa: E402  (sets AGENT_STATE_DIR, sys.path and silences logging)


def heldout(qs):
    out = []
    for q in qs:
        i = q["id"]
        m = re.match(r"pun-(\d+)$", i)
        if (m and int(m.group(1)) >= 10) or i.startswith("jd-cit-") or (re.match(r"lay-(\d+)$", i) and int(i.split("-")[1]) >= 10):
            out.append(q)
    return out


def doc_matches(item, d):
    md, g = d.metadata, item["gold"]
    title = (md.get("act_name") or "").lower()
    if item["category"] == "punishment":
        return ab.norm(g["act"].replace("The ", "")) in ab.norm(title) and str(md.get("section_no") or "") == str(g["section"])
    if item["category"] == "judgment":
        return md.get("doc_id") == g["doc_id"] or ab.norm(g["title"])[:40] in ab.norm(title)
    return any(a in title for a in g["acts"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--systems", default="baseline,agents_old,agents_new")
    ap.add_argument("--tag", default="heldout")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    os.environ["DEFAULT_LLM_PROVIDER"] = "ollama"
    os.environ["LLM_FALLBACK_PROVIDERS"] = ""
    from app.agents import registry
    from app.agents.orchestrator import run_multi_agent
    from app.api.routes import get_active_retriever
    from app.rag.rag_pipeline import run_legal_rag_chain

    qs = heldout(json.loads((ROOT / "benchmark/answer_questions.json").read_text(encoding="utf-8")))
    if a.limit:
        qs = qs[:a.limit]
    registry.update_global({"mode": "shared", "shared_model": a.model})
    retriever = get_active_retriever()
    retriever.retrieve("What is section 103 BNS?", top_k=2)
    print(f"{len(qs)} held-out questions", flush=True)
    ck = ROOT / "benchmark/results" / f"heldout_{a.tag}.partial.json"
    saved = json.loads(ck.read_text(encoding="utf-8")) if ck.exists() else {}
    ret = saved.get("_retrieval", {})
    for item in qs:                                   # retrieval metrics: shared by all systems
        if item["id"] in ret:
            continue
        docs = retriever.retrieve(item["q"], top_k=4)
        hits = [doc_matches(item, d) for d in docs]
        ret[item["id"]] = {"n": len(docs), "hit": any(hits), "precision": round(sum(hits) / max(len(docs), 1), 2)}
    saved["_retrieval"] = ret
    ck.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    for system in a.systems.split(","):
        rows = list(saved.get(system, []))
        done = {r["id"] for r in rows}
        for i, item in enumerate(qs):
            if item["id"] in done:
                continue
            os.environ["LEXCREW_GENERAL"] = "0" if system == "agents_old" else "1"
            t = time.time()
            try:
                if system == "baseline":
                    docs = retriever.retrieve(item["q"], top_k=4)
                    res = run_legal_rag_chain(item["q"], docs, provider="ollama", model_name=a.model)
                    res["llm_calls"] = 0 if not docs else 1
                else:
                    res = run_multi_agent(item["q"])
            except Exception as e:
                res = {"answer": "", "status": "error", "error": f"{type(e).__name__}: {e}", "llm_calls": 0}
            dt = time.time() - t
            sc = ab.score(item, res)
            rows.append({"id": item["id"], "category": item["category"], "q": item["q"], "status": res.get("status"),
                         "verdict": sc["verdict"], "cite_ok": sc["cite_ok"], "declined": sc["declined"], "notes": sc["notes"],
                         "latency_s": round(dt, 1), "llm_calls": res.get("llm_calls", 0), "answer": (res.get("answer") or "")[:700]})
            print(f"[{system} {i + 1}/{len(qs)}] {item['category']:10s} {sc['verdict']:9s} {dt:5.1f}s", flush=True)
            saved[system] = rows
            ck.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    os.environ.pop("LEXCREW_GENERAL", None)

    def summarize(rows):
        n = len(rows)
        cats = {}
        for c in sorted({r["category"] for r in rows}):
            rs = [r for r in rows if r["category"] == c]
            cats[c] = {"n": len(rs), "full": sum(r["verdict"] == "full" for r in rs)}
        lat = sorted(r["latency_s"] for r in rows)
        cit = [r for r in rows if r["cite_ok"] is not None]
        return {"n": n, "full": sum(r["verdict"] == "full" for r in rows),
                "fully_correct_pct": round(100 * sum(r["verdict"] == "full" for r in rows) / max(n, 1), 1),
                "partial": sum(r["verdict"] == "partial" for r in rows), "incorrect": sum(r["verdict"] == "incorrect" for r in rows),
                "by_category": cats, "citation_support_pct": round(100 * sum(bool(r["cite_ok"]) for r in cit) / max(len(cit), 1), 1),
                "human_review_pct": round(100 * sum(r["status"] == "pending_human_review" for r in rows) / max(n, 1), 1),
                "declined_pct": round(100 * sum(r["declined"] for r in rows) / max(n, 1), 1),
                "avg_latency_s": round(statistics.mean(lat), 1), "median_latency_s": round(statistics.median(lat), 1),
                "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in rows), 2)}

    summary = {s: summarize(saved[s]) for s in a.systems.split(",") if saved.get(s)}
    rv = list(ret.values())
    byc = {}
    for item in qs:
        byc.setdefault(item["category"], []).append(ret[item["id"]])
    summary["retrieval_k4"] = {"recall_at_4_pct": round(100 * sum(r["hit"] for r in rv) / max(len(rv), 1), 1),
                               "precision_at_4_pct": round(100 * statistics.mean(r["precision"] for r in rv), 1),
                               "by_category": {c: {"recall": round(100 * sum(r["hit"] for r in v) / len(v), 1),
                                                   "precision": round(100 * statistics.mean(r["precision"] for r in v), 1)}
                                               for c, v in byc.items()}}
    out = ROOT / "benchmark/results" / f"heldout_{a.tag}.json"
    out.write_text(json.dumps({"finished": time.strftime("%Y-%m-%d %H:%M"), "model": a.model, "summary": summary,
                               "rows": {s: saved[s] for s in a.systems.split(",") if saved.get(s)}, "retrieval": ret},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    print("->", out)


if __name__ == "__main__":
    main()
