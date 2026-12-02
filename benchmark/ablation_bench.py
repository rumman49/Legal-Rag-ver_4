"""Controlled agent ablation: identical model, corpus, questions, retrieval settings and scorer; only the agent set changes.

Configurations (LEXCREW_ABLATE, see app.agents.evidence.ablated):
  baseline            original RAG (one retrieval + one model call)   [reused from the held-out run: unaffected by agent flags]
  full                all agents
  no_counterpoint     no Opposing Counsel call and therefore no revision call
  no_redundant_research  only the research agents the question needs; the question is the only query; no issue-spotting call
  no_revision         Opposing Counsel kept, but no second analysis call after objections
  lean                no_counterpoint + no_redundant_research

  python benchmark/ablation_bench.py --model qwen2.5:3b --tag ablation [--configs full,no_counterpoint,...]
Questions: the 40 held-out questions of benchmark/heldout_bench.py. NOTE: the corroborated-objection rule was designed after
reading this split's failures, so these questions measure the CONTRIBUTION OF EACH AGENT, not general accuracy.
"""
import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmark"))
import answer_bench as ab  # noqa: E402
import heldout_bench as hb  # noqa: E402

CONFIGS = {"full": "", "no_counterpoint": "counterpoint", "no_redundant_research": "redundant_research",
           "no_revision": "revision", "lean": "counterpoint,redundant_research"}


def evidence_hit(item, res):
    """Did the retrieved evidence (what the agents actually had) contain the gold source?"""
    g = item["gold"]
    for e in res.get("evidence") or []:
        title, prov = (e.get("title") or "").lower(), (e.get("provision") or "")
        if item["category"] == "punishment":
            if ab.norm(g["act"].replace("The ", "")) in ab.norm(title) and str(g["section"]) in prov:
                return True
        elif item["category"] == "judgment":
            if ab.norm(g["title"])[:40] in ab.norm(title):
                return True
        elif any(a in title for a in g["acts"]):
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--tag", default="ablation")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    os.environ["DEFAULT_LLM_PROVIDER"] = "ollama"
    os.environ["LLM_FALLBACK_PROVIDERS"] = ""
    from app.agents import registry
    from app.agents.orchestrator import run_multi_agent
    from app.api.routes import get_active_retriever

    qs = hb.heldout(json.loads((ROOT / "benchmark/answer_questions.json").read_text(encoding="utf-8")))
    if a.limit:
        qs = qs[:a.limit]
    registry.update_global({"mode": "shared", "shared_model": a.model})
    retriever = get_active_retriever()
    retriever.retrieve("What is section 103 BNS?", top_k=2)
    ck = ROOT / "benchmark/results" / f"ablation_{a.tag}.partial.json"
    saved = json.loads(ck.read_text(encoding="utf-8")) if ck.exists() else {}
    gpu = ab.GPUSampler()
    gpu.start()
    peaks = saved.get("_gpu_peak_mib", {})
    for cfg in a.configs.split(","):
        rows = list(saved.get(cfg, []))
        done = {r["id"] for r in rows}
        os.environ["LEXCREW_ABLATE"] = CONFIGS[cfg]
        gpu.peak = 0
        for i, item in enumerate(qs):
            if item["id"] in done:
                continue
            t = time.time()
            try:
                res = run_multi_agent(item["q"])
            except Exception as e:
                res = {"answer": "", "status": "error", "error": f"{type(e).__name__}: {e}", "llm_calls": 0}
            dt = time.time() - t
            sc = ab.score(item, res)
            rows.append({"id": item["id"], "category": item["category"], "status": res.get("status"), "verdict": sc["verdict"],
                         "cite_ok": sc["cite_ok"], "declined": sc["declined"], "latency_s": round(dt, 1),
                         "llm_calls": res.get("llm_calls", 0), "evidence_hit": evidence_hit(item, res),
                         "evidence_n": len(res.get("evidence") or []), "answer": (res.get("answer") or "")[:500]})
            print(f"[{cfg} {i + 1}/{len(qs)}] {item['category']:10s} {sc['verdict']:9s} {dt:5.1f}s calls={rows[-1]['llm_calls']}", flush=True)
            saved[cfg] = rows
            peaks[cfg] = max(peaks.get(cfg, 0), gpu.peak)
            saved["_gpu_peak_mib"] = peaks
            ck.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    gpu.stop = True
    os.environ.pop("LEXCREW_ABLATE", None)

    # baseline reused from the held-out run (same model, same questions, same scorer)
    hk = ROOT / "benchmark/results/heldout_rule2.json"
    base = json.loads(hk.read_text(encoding="utf-8"))["rows"]["baseline"] if hk.exists() else []
    saved["baseline"] = base

    def summ(rows):
        n = len(rows)
        full = sum(r["verdict"] == "full" for r in rows)
        lat = sorted(r["latency_s"] for r in rows)
        cit = [r for r in rows if r["cite_ok"] is not None]
        eh = [r for r in rows if "evidence_hit" in r]
        out = {"n": n, "fully_correct": full, "fully_correct_pct": round(100 * full / max(n, 1), 1),
               "by_category": {c: f"{sum(r['verdict'] == 'full' for r in rows if r['category'] == c)}/{sum(r['category'] == c for r in rows)}"
                               for c in sorted({r['category'] for r in rows})},
               "citation_support_pct": round(100 * sum(bool(r["cite_ok"]) for r in cit) / max(len(cit), 1), 1),
               "human_review_pct": round(100 * sum(r["status"] == "pending_human_review" for r in rows) / max(n, 1), 1),
               "declined_pct": round(100 * sum(r["declined"] for r in rows) / max(n, 1), 1),
               "avg_latency_s": round(statistics.mean(lat), 1), "median_latency_s": round(statistics.median(lat), 1),
               "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in rows), 2)}
        if eh:
            out["evidence_recall_pct"] = round(100 * sum(r["evidence_hit"] for r in eh) / len(eh), 1)
            out["evidence_items_avg"] = round(statistics.mean(r["evidence_n"] for r in eh), 1)
        return out

    summary = {c: summ(saved[c]) for c in ["baseline"] + a.configs.split(",") if saved.get(c)}
    for c in summary:
        if c in peaks:
            summary[c]["gpu_peak_mib"] = peaks[c]
    out = ROOT / "benchmark/results" / f"ablation_{a.tag}.json"
    out.write_text(json.dumps({"finished": time.strftime("%Y-%m-%d %H:%M"), "model": a.model, "questions": len(qs), "summary": summary,
                               "rows": {c: saved[c] for c in summary}}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    print("->", out)


if __name__ == "__main__":
    main()
