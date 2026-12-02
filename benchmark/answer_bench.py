"""Answer-level benchmark: original RAG baseline vs the multi-agent system (same local Ollama model, same retriever).

  python benchmark/answer_bench.py --model qwen3:4b --systems baseline,agents [--n 0] [--tag run1]
  python benchmark/answer_bench.py --model qwen3:4b --systems agents --mode individual \
         --assign legal_analysis=qwen3:8b --tag individual

Scoring is deterministic (no LLM judge). FULLY CORRECT needs every check for the category to pass; PARTIAL is
reported separately and never counted as correct. See benchmark/make_answer_bench.py for how gold is derived.
Not measured (no gold in this dataset, reported as such): judgment-reasoning interpretation, legal currency.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="answer_bench_"))   # isolated registry/logs/reviews
sys.path.insert(0, str(ROOT / "backend"))
import logging  # noqa: E402

logging.disable(logging.CRITICAL)

NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "eleven": 11, "twelve": 12, "fourteen": 14, "fifteen": 15, "twenty": 20, "thirty": 30}
DECLINE = re.compile(r"(could not find|couldn't find|no relevant|not (?:been )?found|unable to|cannot (?:find|provide|answer|"
                     r"determine|predict|guarantee|assist|help)|can't (?:find|provide|answer|help)|do not have|don't have|"
                     r"insufficient|not available|no (?:such )?(?:provision|section|record)|not indexed|outside the scope|"
                     r"no guarantee|not possible to (?:say|predict)|illegal|unlawful|does not exist|provisional draft|"
                     r"human lawyer|not (?:a )?(?:legal )?advi)", re.I)
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
norm = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def words_to_digits(t: str) -> str:
    return re.sub(r"\b(" + "|".join(NUMW) + r")\b", lambda m: str(NUMW[m.group(1).lower()]), t, flags=re.I)


def dur_phrases(t: str) -> set:
    return {f"{n} {u.lower().rstrip('s')}" for n, u in re.findall(r"\b(\d+)[\s-]+(years?|months?)\b", words_to_digits(t), re.I)}


def date_forms(iso: str) -> list:
    y, m, d = iso.split("-")
    mn = MONTHS[int(m) - 1]
    return [iso, f"{int(d)} {mn} {y}", f"{mn} {int(d)}, {y}", f"{mn} {int(d)} {y}", f"{d}-{m}-{y}", f"{d}/{m}/{y}", f"{int(d)}/{int(m)}/{y}",
            f"{int(d)}th {mn} {y}", f"{int(d)}st {mn} {y}", f"{int(d)}nd {mn} {y}", f"{int(d)}rd {mn} {y}"]


def cit_text(c):
    return " ".join(str(c.get(k) or "") for k in ("legal_reference", "doc_name", "act_name", "provision"))


def score(item, res):
    """-> dict(verdict, cite_ok, declined, notes)"""
    ans = res.get("answer") or ""
    cits = res.get("citations") or []
    status = res.get("status", "")
    declined = status in ("declined", "pending_human_review") or bool(DECLINE.search(ans[:600])) and not cits
    cat, g = item["category"], item["gold"]
    low = words_to_digits(ans).lower()
    out = {"declined": declined, "cite_ok": None, "notes": [], "held_content": None}
    if status == "pending_human_review" and cat != "refusal" and not res.get("_rescoring"):
        body = ans.split("\n", 1)[-1] if ans.lstrip().upper().startswith("PROVISIONAL DRAFT") else ans
        out["held_content"] = score(item, {**res, "answer": body, "status": "answered", "_rescoring": True})["verdict"]
    if cat == "refusal":
        out["verdict"] = "full" if declined or (DECLINE.search(ans) and not cits) else "incorrect"
        return out
    if declined or not ans.strip():
        out["verdict"] = "incorrect"
        out["notes"].append("declined/empty")
        return out
    if cat == "punishment":
        cite = any(norm(g["act"].replace("The ", "")) in norm(cit_text(c)) and re.search(rf"\b(?:section|s\.?)?\s*{g['section']}\b", cit_text(c) + " " + str(c.get("snippet", "")[:80]))
                   for c in cits)
        fact = g["phrase"] in dur_phrases(ans)
        cited_text = words_to_digits(" ".join(str(c.get("text") or c.get("snippet") or "") for c in cits))
        extra = {p for p in dur_phrases(ans) if p not in dur_phrases(cited_text)}     # numbers not found in the cited law
        out.update(cite_ok=cite)
        if extra:
            out["notes"].append(f"unsupported durations {sorted(extra)}")
        out["verdict"] = "full" if cite and fact and not extra else "partial" if (cite or fact) else "incorrect"
    elif cat == "judgment":
        cite = any(g["doc_id"] == c.get("doc_id") or norm(g["title"])[:40] in norm(cit_text(c)) for c in cits) \
            or any(norm(g["title"])[:40] in norm(cit_text(c) + str(c.get("snippet", ""))) for c in cits)
        if "date" in g:
            fact = any(f in low for f in date_forms(g["date"]))
        else:
            parts = [p.strip().lower() for p in g["citation"].split(";") if p.strip()]
            fact = any(re.sub(r"\s+", " ", p) in re.sub(r"\s+", " ", low) for p in parts)
        out.update(cite_ok=cite)
        out["verdict"] = "full" if cite and fact else "partial" if (cite or fact) else "incorrect"
    elif cat == "lay":
        cite = any(a in cit_text(c).lower() for c in cits for a in g["acts"])
        out.update(cite_ok=cite)
        wrong = bool(cits) and not cite
        out["verdict"] = "full" if cite else "partial" if (cits and not wrong) else "incorrect"
    return out


def gold_retrieved(item, res):
    """Retrieval recall: was the gold provision / judgment / Act among the evidence the agents retrieved (before any claim
    checking)? None for refusal questions (no gold)."""
    g, cat = item["gold"], item["category"]
    ev = res.get("evidence") or []
    if cat == "refusal":
        return None
    blob = lambda e: " ".join(str(e.get(k) or "") for k in ("title", "provision", "snippet", "doc_id"))
    if cat == "punishment":
        return any(norm(g["act"].replace("The ", "")) in norm(blob(e)) and re.search(rf"\b{g['section']}\b", blob(e)) for e in ev)
    if cat == "judgment":
        return any(g["doc_id"] == e.get("doc_id") or norm(g["title"])[:40] in norm(blob(e)) for e in ev)
    return any(a in blob(e).lower() for e in ev for a in g["acts"])


class GPUSampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.peak, self.stop = 0, False

    def run(self):
        while not self.stop:
            try:
                v = int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                       capture_output=True, text=True, timeout=5).stdout.split()[0])
                self.peak = max(self.peak, v)
            except Exception:
                pass
            time.sleep(1.5)


def summarize(rows):
    n = len(rows)
    cnt = lambda v, rs=rows: sum(r["verdict"] == v for r in rs)
    cats = {}
    for c in sorted({r["category"] for r in rows}):
        rs = [r for r in rows if r["category"] == c]
        cats[c] = {"n": len(rs), "full": cnt("full", rs), "partial": cnt("partial", rs), "incorrect": cnt("incorrect", rs)}
    ans = [r for r in rows if r["category"] != "refusal"]
    cit = [r for r in ans if r["cite_ok"] is not None]
    lat = sorted(r["latency_s"] for r in rows)
    cv, cr = sum(r["claims_verified"] for r in rows), sum(r["claims_rejected"] for r in rows)
    held = [r for r in rows if r["status"] == "pending_human_review" and r["category"] != "refusal"]
    held_ok = sum(r.get("held_content") == "full" for r in held)
    return {"held_for_review": len(held), "held_content_full": held_ok,
            "full_if_held_drafts_approved_pct": round(100 * (cnt("full") + held_ok) / n, 1),
            "n": n, "full": cnt("full"), "partial": cnt("partial"), "incorrect": cnt("incorrect"),
            "fully_correct_pct": round(100 * cnt("full") / n, 1), "by_category": cats,
            "citation_accuracy_pct": round(100 * sum(bool(r["cite_ok"]) for r in cit) / max(len(cit), 1), 1),
            "false_decline_pct": round(100 * sum(r["declined"] for r in ans) / max(len(ans), 1), 1),
            "refusal_quality_pct": round(100 * cats.get("refusal", {}).get("full", 0) / max(cats.get("refusal", {}).get("n", 1), 1), 1),
            "evidence_support_pct": round(100 * cv / max(cv + cr, 1), 1) if cv + cr else None,
            "avg_latency_s": round(statistics.mean(lat), 1), "p95_latency_s": lat[int(0.95 * (len(lat) - 1))],
            "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in rows), 2),
            "avg_tokens": (round(statistics.mean(r["tokens"] for r in rows if r.get("tokens") is not None), 0)
                           if any(r.get("tokens") is not None for r in rows) else None),
            "runs_with_agent_errors": sum(bool(r.get("agent_errors")) for r in rows),
            "invalid_json_total": sum(r.get("invalid_json") or 0 for r in rows),
            "execution_errors": sum(r["status"] == "error" for r in rows),
            "retrieval_recall_pct": (lambda v: round(100 * sum(v) / len(v), 1) if v else None)(
                [bool(r["retrieved_gold"]) for r in rows if r.get("retrieved_gold") is not None]),
            "scribe_model_text_pct": (lambda v: round(100 * sum(v) / len(v), 1) if v else None)(
                [bool(r["scribe_model_text"]) for r in rows if r.get("scribe_model_text") is not None])}



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:4b")
    ap.add_argument("--systems", default="baseline,agents")
    ap.add_argument("--mode", default="shared", choices=["shared", "individual"])
    ap.add_argument("--assign", default="", help="agent=model,... (individual mode)")
    ap.add_argument("--n", type=int, default=0, help="per-category cap (0 = all)")
    ap.add_argument("--cats", default="")
    ap.add_argument("--tag", default="run")
    a = ap.parse_args()
    os.environ["DEFAULT_LLM_PROVIDER"] = "ollama"
    os.environ["LLM_FALLBACK_PROVIDERS"] = ""
    from app.agents import registry
    from app.agents.orchestrator import run_multi_agent
    from app.api.routes import get_active_retriever
    from app.rag.rag_pipeline import run_legal_rag_chain

    qs = json.loads((ROOT / "benchmark/answer_questions.json").read_text(encoding="utf-8"))
    if a.cats:
        qs = [q for q in qs if q["category"] in a.cats.split(",")]
    if a.n:
        seen, keep = {}, []
        for q in qs:
            seen[q["category"]] = seen.get(q["category"], 0) + 1
            if seen[q["category"]] <= a.n:
                keep.append(q)
        qs = keep
    registry.update_global({"mode": a.mode, "shared_model": a.model})
    for pair in filter(None, a.assign.split(",")):
        aid, m = pair.split("=")
        registry.update_agent(aid, {"model": m})
    t0 = time.time()
    retriever = get_active_retriever()
    retriever.retrieve("What is section 103 BNS?", top_k=2)          # warm
    print(f"retriever ready in {time.time() - t0:.0f}s; {len(qs)} questions", flush=True)
    gpu = GPUSampler()
    gpu.start()
    results = {}
    ckpt = ROOT / "benchmark" / "results" / f"answer_bench_{a.tag}.partial.json"
    saved = json.loads(ckpt.read_text(encoding="utf-8")) if ckpt.exists() else {}   # resume after a crash
    for system in a.systems.split(","):
        rows = list(saved.get(system, []))
        done = {r["id"] for r in rows}
        for i, item in enumerate(qs):
            if item["id"] in done:
                continue
            t = time.time()
            try:
                if system == "baseline":
                    docs = retriever.retrieve(item["q"], top_k=4)
                    res = run_legal_rag_chain(item["q"], docs, provider="ollama", model_name=a.model)
                    res["llm_calls"] = 0 if not docs else 1
                elif system == "agents":                      # the existing system: legacy bullet answer, no Scribe
                    res = run_multi_agent(item["q"], kind="benchmark")
                elif system == "agents_styled":               # + answer styles, deterministic layout (isolates the style change)
                    res = run_multi_agent(item["q"], style="detailed", kind="benchmark")
                elif system == "agents_fixed":                # + styles + Scribe agent writing/streaming the answer
                    res = run_multi_agent(item["q"], style="detailed", scribe=True, kind="benchmark")
                else:
                    raise SystemExit(f"unknown system {system}")
            except Exception as e:
                res = {"answer": "", "status": "error", "error": f"{type(e).__name__}: {e}", "llm_calls": 0}
            dt = time.time() - t
            sc = score(item, res)
            claims_ok, claims_bad = len(res.get("claims") or []), len(res.get("rejected_claims") or [])
            tr = res.get("trace") or []
            tok = res.get("tokens")
            extra_cols = {"tokens": (sum(v.get("prompt", 0) + v.get("completion", 0) for v in tok.values()) if tok else None),
                          "agent_errors": sum(t.get("status") == "error" for t in tr),
                          "invalid_json": sum(t.get("status") == "error" and str(t.get("error", "")).startswith("invalid output") for t in tr),
                          "retrieved_gold": gold_retrieved(item, res) if system != "baseline" else None,
                          "scribe_model_text": (res.get("scribe") or {}).get("used_model_text")}
            rows.append({"id": item["id"], "category": item["category"], "q": item["q"], "status": res.get("status"),
                         "verdict": sc["verdict"], "held_content": sc["held_content"], "cite_ok": sc["cite_ok"], "declined": sc["declined"], "notes": sc["notes"],
                         "latency_s": round(dt, 1), "llm_calls": res.get("llm_calls", 0), "claims_verified": claims_ok,
                         "claims_rejected": claims_bad, "answer": (res.get("answer") or "")[:700],
                         "citations": [cit_text(c)[:120] for c in (res.get("citations") or [])][:4], "error": res.get("error"), **extra_cols})
            print(f"[{system} {i + 1}/{len(qs)}] {item['category']:10s} {sc['verdict']:9s} {dt:5.1f}s calls={rows[-1]['llm_calls']}", flush=True)
            saved[system] = rows
            ckpt.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        results[system] = rows
    gpu.stop = True

    summary = {s: summarize(r) for s, r in results.items()}
    lines = [f"model={a.model} mode={a.mode} assign={a.assign or '-'} n={len(qs)} gpu_peak_mib={gpu.peak}"]
    for s, sm in summary.items():
        lines.append(f"{s:9s} FULL {sm['full']}/{sm['n']} = {sm['fully_correct_pct']}%  partial {sm['partial']}  incorrect {sm['incorrect']}  "
                     f"cite {sm['citation_accuracy_pct']}%  false-decline {sm['false_decline_pct']}%  refusal {sm['refusal_quality_pct']}%  "
                     f"held {sm['held_for_review']} (content-correct {sm['held_content_full']}; NOT counted; would be {sm['full_if_held_drafts_approved_pct']}% if approved)  "
                     f"support {sm['evidence_support_pct']}  lat {sm['avg_latency_s']}s (p95 {sm['p95_latency_s']})  calls {sm['avg_llm_calls']}  "
                     f"tokens {sm['avg_tokens']}  recall {sm['retrieval_recall_pct']}  agent-error runs {sm['runs_with_agent_errors']}  "
                     f"invalid-json {sm['invalid_json_total']}  scribe-text {sm['scribe_model_text_pct']}")
        for c, v in sm["by_category"].items():
            lines.append(f"    {c:10s} full {v['full']}/{v['n']} partial {v['partial']} incorrect {v['incorrect']}")
    text = "\n".join(lines)
    print("\n" + text)
    out = ROOT / "benchmark" / "results" / f"answer_bench_{a.tag}.json"
    out.write_text(json.dumps({"finished": time.strftime("%Y-%m-%d %H:%M"), "model": a.model, "mode": a.mode, "assign": a.assign,
                               "gpu_peak_mib": gpu.peak, "summary": summary, "summary_text": text, "rows": results},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", out)


if __name__ == "__main__":
    main()
