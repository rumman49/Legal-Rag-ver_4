"""Targeted local-model comparison for the shared Ollama model (not the full benchmark).

Runs the real Legal Analysis agent (same prompt, schema, validator) on real corpus excerpts and measures:
JSON/schema validity, verbatim-quote fidelity, key-fact presence, latency, VRAM.

  python benchmark/model_bench.py qwen2.5:3b qwen2.5:7b qwen3:4b qwen3:8b
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("AGENT_STATE_DIR", tempfile.mkdtemp(prefix="modelbench_"))
sys.path.insert(0, str(ROOT / "backend"))

from langchain_core.documents import Document  # noqa: E402

from app.agents import registry  # noqa: E402
from app.agents.evidence import EvidenceStore  # noqa: E402
from app.agents.llm import RunContext, gpu_status  # noqa: E402
from app.agents.reasoning import run_analysis  # noqa: E402
from app.agents.verify import match_quote  # noqa: E402
from app.core.config import settings  # noqa: E402

CASES = [  # (act substring, section_no, question, key facts any-of)
    ("Bharatiya Nyaya Sanhita", "103", "What is the punishment for murder under section 103 BNS?", ["death", "life"]),
    ("Bharatiya Nyaya Sanhita", "106", "What is the punishment for causing death by negligence under BNS 106?", ["five years"]),
    ("Bharatiya Nyaya Sanhita", "318", "What is the punishment for cheating under section 318 BNS?", ["seven years", "three years"]),
    ("Bharatiya Nyaya Sanhita", "303", "What is the punishment for theft under section 303 BNS?", ["three years"]),
    ("Negotiable Instruments Act", "138", "What happens if a cheque is dishonoured for insufficient funds under section 138?", ["two years", "twice"]),
    ("Negotiable Instruments Act", "139", "What presumption does section 139 of the Negotiable Instruments Act raise?", ["presum"]),
    ("Code of Civil Procedure", "9", "Which courts can try suits under section 9 CPC?", ["civil nature", "cognizance"]),
    ("Bharatiya Nyaya Sanhita", "100", "How is culpable homicide defined in section 100 BNS?", ["death"]),
]


def load_evidence():
    want = {(a, s) for a, s, *_ in CASES}
    h = json.loads((Path(settings.CORPUS_DIRECTORY) / "manifest.json").read_text(encoding="utf8"))["chunker_hash"]
    found = {}
    for line in open(Path(settings.CORPUS_DIRECTORY) / "chunks" / h / "chunks.jsonl", encoding="utf8"):
        if '"section_no"' not in line:
            continue
        r = json.loads(line)
        for a, s in want:
            if r.get("document_type") == "act" and a in (r.get("act_title") or "") and str(r.get("section_no")) == s \
                    and (a, s) not in found and "Amendment" not in r["act_title"]:
                found.setdefault((a, s), []).append(r)
        if len(found) == len(want) and all(found.values()):
            pass
    return found


def doc_from(r):
    return Document(page_content=r["text"], metadata={
        "document_type": "act", "act_name": r["act_title"], "section_no": str(r["section_no"]),
        "section_title": r.get("section_heading"), "hierarchy_path": r.get("provision_path")})


def run_model(model, evidence):
    ok = valid = quoted = facts = calls = 0
    ms = []
    for a, s, q, keys in CASES:
        rows = evidence.get((a, s), [])[:3]
        if not rows:
            continue
        store = EvidenceStore()
        store.add_documents([doc_from(r) for r in rows], "legislation_research")
        ctx = RunContext()
        t0 = time.time()
        with mock.patch.object(registry, "resolve_model", return_value=("http://localhost:11434", model)):
            out = run_analysis(ctx, q, store)
        ms.append((time.time() - t0) * 1000)
        calls += ctx.llm_calls
        ok += 1
        if out and out.claims:
            valid += 1
            by = store.by_id()
            qs = [match_quote(c.quote, by[c.evidence_ids[0]].text)[0] for c in out.claims if c.quote and c.evidence_ids and c.evidence_ids[0] in by]
            quoted += bool(qs) and all(qs)
            facts += any(k in " ".join(c.text.lower() for c in out.claims) for k in keys)
    g = gpu_status()
    return {"model": model, "cases": ok, "valid_json": valid, "quotes_verbatim": quoted, "key_fact_present": facts,
            "avg_s": round(sum(ms) / max(len(ms), 1) / 1000, 1), "llm_calls": calls,
            "vram_mib": next((m["vram_mib"] for m in g["ollama_loaded"] if m["model"].startswith(model.split(":")[0])), None),
            "gpu_used_mib": g["gpu_used_mib"]}


if __name__ == "__main__":
    ev = load_evidence()
    print("evidence found for", sum(1 for v in ev.values() if v), "of", len(CASES), "cases", flush=True)
    for m in sys.argv[1:]:
        print(json.dumps(run_model(m, ev)), flush=True)
