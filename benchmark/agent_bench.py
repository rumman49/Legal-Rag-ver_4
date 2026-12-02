"""Answer-level benchmark: existing RAG baseline vs the multi-agent pipeline, same questions, same Ollama model.

Both architectures are called over HTTP on the running server (the corpus is ~7 GB in RAM; do not load a second copy):
    baseline : POST /api/ask         (provider=ollama)   -> retrieve + one grounded answer (+ one repair call if needed)
    multi    : POST /api/agents/ask                       -> the agent workflow

Steps:
    python benchmark/agent_bench.py build                     # freeze benchmark/agent_eval_set.json (seeded sample)
    python benchmark/agent_bench.py run --arch multi --tag shared-3b [--n 20]
    python benchmark/agent_bench.py run --arch baseline --tag baseline-3b
Results: benchmark/results/agent_<tag>.json (per-question rows) and agent_<tag>.txt (summary).

GRADING IS AUTOMATIC AND DELIBERATELY STRICT, but it is a proxy for legal correctness, not a lawyer's judgement:
  fully correct  = expected authority is among the cited sources AND every key fact (number+unit taken from the
                   provision text in the corpus) appears in the answer AND no number in the answer is absent from
                   the cited sources AND the answer was actually delivered (not held for review / declined).
                   For questions that must be refused (not in corpus / not a legal question) = a refusal.
  partial        = right authority but a key fact is missing / an unsupported number appears / answer held for human
                   review / declined although the authority had been retrieved.
  incorrect      = wrong or missing authority, or an answer to a question that had to be refused.
Partial answers are NEVER counted as correct. Nothing is removed from the set after seeing results.
"""
import argparse
import json
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "benchmark" / "agent_eval_set.json"
SEED = 20261202
SIZES = {"prov_exact": 10, "prov_nl": 8, "case_name": 8, "case_para": 4, "lay": 10, "none": 6}
WORDNUM = {"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
           "ten": "10", "twelve": "12", "fourteen": "14", "fifteen": "15", "twenty": "20", "thirty": "30"}
UNITS = r"(years?|months?|days?|rupees|lakh|thousand|per\s*cent|hours?|weeks?)"
FACT_RE = re.compile(r"\b(\d+|" + "|".join(WORDNUM) + r")\s+" + UNITS, re.I)
norm = lambda s: "".join(c for c in (s or "").lower() if c.isalnum())


def toks(s):
    return [WORDNUM.get(t, t) for t in re.findall(r"\w+", (s or "").lower())]


def nums(s):
    return {t for t in toks(s) if t.isdigit()}


def facts_of(text):
    out, seen = [], set()
    for m in FACT_RE.finditer(text[:4000]):
        n = WORDNUM.get(m.group(1).lower(), m.group(1))
        key = (n, m.group(2).lower().rstrip("s"))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out[:2]


# ---- dataset ----------------------------------------------------------------------------------------------

def build():
    rnd = random.Random(SEED)
    full = json.loads((ROOT / "benchmark/full_questions.json").read_text(encoding="utf-8"))
    lay = json.loads((ROOT / "benchmark/lay_questions.json").read_text(encoding="utf-8"))
    items = []
    for kind in ("prov_exact", "prov_nl", "case_name", "case_para"):
        for it in rnd.sample(full[kind], SIZES[kind]):
            items.append({"kind": kind, **it})
    for it in rnd.sample(lay["lay"], SIZES["lay"]):
        items.append({"kind": "lay", **it})
    for q in rnd.sample(full["none"] + lay["none"], SIZES["none"]):
        items.append({"kind": "none", "q": q})
    items += [{"kind": "none", "q": "What does section 9999 of the Bharatiya Nyaya Sanhita, 2023 say?"},
              {"kind": "none", "q": "Summarise Ramesh Kumar Atlantis v. Union of Mars"}]
    # key facts: stream the corpus once (no 7 GB load) and read the real provision text
    want = {(norm(i["act"]), str(i["sec"])): i for i in items if i["kind"].startswith("prov")}
    chunk_file = next((ROOT / "data/build_full/chunks").glob("*/chunks.jsonl"))
    texts = {}
    with open(chunk_file, encoding="utf-8") as fh:
        for ln in fh:
            if '"section_no"' not in ln:
                continue
            r = json.loads(ln)
            k = (norm(r.get("act_title")), str(r.get("section_no")))
            if k in want:
                texts[k] = texts.get(k, "") + " " + r.get("text", "")
    for k, it in want.items():
        it["facts"] = facts_of(texts.get(k, ""))
        it["gold_found_in_corpus"] = k in texts
    EVAL.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {EVAL} ({len(items)} questions); provision items with key facts: "
          f"{sum(1 for i in want.values() if i['facts'])}/{len(want)}")


# ---- grading ----------------------------------------------------------------------------------------------

REFUSAL_RE = re.compile(r"i could not find|is not in my legal database|could not be generated|mere legal database mein|"
                        r"nahi mila|नहीं मिला|no legal sources", re.I)


def norm_cites(arch, resp):
    out = []
    for c in resp.get("citations") or []:
        out.append({"title": c.get("case_title") or c.get("act_name") or "", "provision": c.get("provision") or "",
                    "section": str(c.get("section_no") or ""), "type": c.get("document_type") or c.get("kind") or "",
                    "text": c.get("text") or c.get("snippet") or ""})
    return out


def is_refusal(arch, resp):
    if arch == "multi":
        return resp.get("status") == "declined"
    return not resp.get("citations") or bool(REFUSAL_RE.search(resp.get("answer") or ""))


def authority_hit(it, cites):
    k = it["kind"]
    if k.startswith("prov"):
        return [c for c in cites if norm(c["title"]) == norm(it["act"]) and
                (c["section"] == str(it["sec"]) or re.search(rf"\b{re.escape(str(it['sec']))}\b", c["provision"]))]
    if k.startswith("case"):
        return [c for c in cites if norm(c["title"]) == norm(it["title"])]
    if k == "lay":
        return [c for c in cites if c["type"] != "judgment" and any(a in c["title"].lower() for a in it["acts"])]
    return []


def grade(arch, it, resp):
    cites = norm_cites(arch, resp)
    status = resp.get("status") or ("answered" if not is_refusal(arch, resp) else "declined")
    answer = resp.get("answer") or ""
    refused = is_refusal(arch, resp)
    row = {"kind": it["kind"], "q": it["q"][:140], "status": status, "refused": refused, "llm_calls": resp.get("llm_calls"),
           "citations": len(cites)}
    if it["kind"] == "none":
        row["grade"] = "correct" if refused else "incorrect"
        row.update(hit=None, precision=None, support=None)
        return row
    hits = authority_hit(it, cites)
    row["hit"] = bool(hits)
    row["precision"] = round(len(hits) / len(cites), 3) if cites else 0.0
    # claim-to-evidence support: numbers in the answer must occur in the cited text (or the question)
    body = re.sub(r"\[(?:E|Source )?[\d, E]+\]|\[Source \d+\]", " ", answer)
    body = re.sub(r"PROVISIONAL DRAFT.*?\n", " ", body)
    src = nums(" ".join(c["text"] + " " + c["title"] + " " + c["provision"] for c in cites) + " " + it["q"])
    unsupported = nums(body) - src
    row["unsupported_numbers"] = sorted(unsupported)[:5]
    row["support"] = 1.0 if not nums(body) else round(1 - len(unsupported) / len(nums(body)), 3)
    ans_toks, ans_nums = " ".join(toks(answer)), nums(answer)
    missing = [f for f in it.get("facts", []) if not (f[0] in ans_nums and re.search(rf"\b{f[1]}", ans_toks))]
    row["missing_facts"] = missing
    delivered = status == "answered" and not refused
    if hits and delivered and not missing and not unsupported:
        row["grade"] = "correct"
    elif hits and not (delivered and not missing and not unsupported):
        row["grade"] = "partial"
    elif refused or status == "pending_human_review":
        row["grade"] = "partial" if hits else "incorrect"
    else:
        row["grade"] = "incorrect"
    return row


# ---- run --------------------------------------------------------------------------------------------------

def gpu_used():
    try:
        s = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5).stdout.split()[0]
        return int(s)
    except Exception:
        return None


def run(args):
    items = json.loads(EVAL.read_text(encoding="utf-8"))
    if args.n:
        rnd = random.Random(SEED)
        items = rnd.sample(items, min(args.n, len(items)))
    rows, peak = [], 0
    with httpx.Client(base_url=args.base, timeout=600) as cl:
        for i, it in enumerate(items, 1):
            t0 = time.time()
            try:
                for attempt in range(8):          # the dev server reloads on every file edit: wait for it, then retry
                    try:
                        if args.arch == "multi":
                            r = cl.post("/api/agents/ask", json={"query": it["q"], "explain": False})
                        else:
                            r = cl.post("/api/ask", json={"query": it["q"], "provider": "ollama", "model_name": args.model})
                        r.raise_for_status()
                        break
                    except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError):
                        time.sleep(45)
                else:
                    raise RuntimeError("server unreachable")
                resp = r.json()
                if args.arch == "baseline":      # 1 generation + 1 repair call when the verifier asked for it
                    resp["llm_calls"] = 0 if not resp.get("citations") else 1 + int(bool((resp.get("verification") or {}).get("repaired")))
            except Exception as e:
                resp = {"answer": f"ERROR {type(e).__name__}: {e}", "citations": [], "status": "error"}
            g = gpu_used()
            peak = max(peak, g or 0)
            row = grade(args.arch, it, resp)
            row["seconds"] = round(time.time() - t0, 1)
            if row["status"] == "error":
                row["grade"] = "incorrect"
            rows.append(row)
            print(f"[{i}/{len(items)}] {row['kind']:10s} {row['grade']:9s} {row['status']:21s} {row['seconds']:6.1f}s  {it['q'][:60]}", flush=True)
    summarize(args, rows, peak)


def summarize(args, rows, peak):
    n = len(rows)
    cnt = lambda g: sum(1 for r in rows if r["grade"] == g)
    ans = [r for r in rows if r["kind"] != "none"]
    hit = [r for r in ans if r["hit"] is not None]
    kinds = {}
    for r in rows:
        kinds.setdefault(r["kind"], []).append(r)
    lines = [f"tag={args.tag} arch={args.arch} n={n}",
             f"fully correct : {cnt('correct')}/{n} = {100*cnt('correct')/n:.1f}%",
             f"partial       : {cnt('partial')}/{n} = {100*cnt('partial')/n:.1f}%",
             f"incorrect     : {cnt('incorrect')}/{n} = {100*cnt('incorrect')/n:.1f}%",
             f"refusal rate  : {100*sum(r['refused'] for r in rows)/n:.1f}%   held for human review: "
             f"{sum(r['status']=='pending_human_review' for r in rows)}",
             f"citation accuracy (expected authority cited): {100*sum(r['hit'] for r in hit)/max(1,len(hit)):.1f}%",
             f"source relevance (precision of cited sources): {100*statistics.mean(r['precision'] for r in hit):.1f}%" if hit else "",
             f"claim-to-evidence support (answer numbers found in sources): {100*statistics.mean(r['support'] for r in hit):.1f}%" if hit else "",
             "legal provision accuracy: " + (f"{100*sum(r['hit'] for r in ans if r['kind'].startswith('prov'))/max(1,sum(1 for r in ans if r['kind'].startswith('prov'))):.1f}%"),
             "case-law accuracy: " + (f"{100*sum(r['hit'] for r in ans if r['kind'].startswith('case'))/max(1,sum(1 for r in ans if r['kind'].startswith('case'))):.1f}%"),
             f"avg response time: {statistics.mean(r['seconds'] for r in rows):.1f}s   "
             f"avg LLM calls/question: {statistics.mean((r['llm_calls'] or 0) for r in rows):.2f}",
             f"GPU memory used (whole GPU incl. other processes), peak: {peak} MiB", "", "by kind:"]
    for k, rs in kinds.items():
        lines.append(f"  {k:10s} n={len(rs):2d} correct={sum(r['grade']=='correct' for r in rs):2d} "
                     f"partial={sum(r['grade']=='partial' for r in rs):2d} incorrect={sum(r['grade']=='incorrect' for r in rs):2d}")
    lines += ["", "non-correct:"] + [f"  {r['grade']:9s} {r['kind']:10s} {r['status']:21s} miss={r.get('missing_facts')} "
                                     f"unsup={r.get('unsupported_numbers')} | {r['q'][:80]}" for r in rows if r["grade"] != "correct"]
    out = ROOT / "benchmark/results"
    (out / f"agent_{args.tag}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"agent_{args.tag}.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "run"])
    ap.add_argument("--arch", choices=["baseline", "multi"], default="multi")
    ap.add_argument("--tag", default="run")
    ap.add_argument("--n", type=int, default=0)
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--model", default=None, help="Ollama model for the baseline (default: server's OLLAMA_MODEL)")
    a = ap.parse_args()
    build() if a.cmd == "build" else run(a)
