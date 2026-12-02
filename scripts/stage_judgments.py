"""Stage judgments for ingestion WITHOUT touching the production index.

For every candidate listed in data/staging/judgments/manifest.json this script
  1. keeps the original download byte-for-byte (sha256 recorded) and makes a separate normalised copy if the file carries a
     wrapper header before %PDF,
  2. extracts text with the SAME loader and the SAME judgment-aware chunker the production ingestion uses (dry run:
     nothing is embedded or written to Chroma),
  3. verifies the document against what the candidate is supposed to be (title, date, bench, case number, citation,
     completeness, duplicates in the existing corpus) and records every check, pass or fail,
  4. writes data/staging/judgments/<key>/record.json with status "awaiting_human_approval".

It never approves anything. Approval is a separate human step: scripts/approve_staged_judgment.py.

  .venv\\Scripts\\python.exe scripts/stage_judgments.py [--only key1,key2] [--skip-corpus-scan]
"""
import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
STAGE = ROOT / "data" / "staging" / "judgments"
CHUNKS = ROOT / "data/build_full/chunks/215006d42b58/chunks.jsonl"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def date_forms(iso: str):
    y, m, d = iso.split("-")
    mn = MONTHS[int(m) - 1]
    di = int(d)
    return [f"{d}/{m}/{y}", f"{di}/{int(m)}/{y}", f"{d}-{m}-{y}", f"{di} {mn} {y}", f"{mn} {di}, {y}", f"{mn} {di} {y}",
            f"{di}th {mn} {y}", f"{di}st {mn} {y}", f"{di}nd {mn} {y}", f"{di}rd {mn} {y}", f"{di}.{int(m)}.{y}", f"{d}.{m}.{y}"]


def squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def corpus_scan(tokens_sets):
    """Looks for the same case already in the production corpus (title tokens must ALL occur in a judgment title)."""
    hits = {k: {} for k in tokens_sets}
    if not CHUNKS.exists():
        return {k: {"scanned": False} for k in tokens_sets}
    pat = re.compile(r'"act_title": "([^"]*)"')
    with open(CHUNKS, encoding="utf-8") as fh:
        for line in fh:
            head = line[:700]
            if '"judgment"' not in head:
                continue
            m = pat.search(head)
            if not m:
                continue
            t = squash(m.group(1))
            for k, toks in tokens_sets.items():
                if all(squash(x) in t for x in toks):
                    hits[k][m.group(1)] = hits[k].get(m.group(1), 0) + 1
    return {k: {"scanned": True, "matching_titles": v} for k, v in hits.items()}


def stage_one(cand, corpus):
    from app.corpus_build.build import chunker_hash, process_doc
    from app.corpus_build.live_ingest import default_opts
    from app.corpus_build.loaders import load_any

    key = cand["key"]
    out = STAGE / key
    out.mkdir(parents=True, exist_ok=True)
    rec = {"key": key, "staged_at": time.strftime("%Y-%m-%d %H:%M:%S"), "status": "not_obtained", "approval": None,
           "expected": cand["expected"], "source": cand.get("source"), "notes": cand.get("notes", [])}
    src = cand.get("file")
    if not src:
        rec["checks"] = {"obtained": {"pass": False, "detail": cand.get("reason", "no file")}}
        (out / "record.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        return rec
    path = STAGE / "_downloads" / src
    raw_bytes = path.read_bytes()
    rec["original"] = {"file": f"{key}/original{path.suffix}", "sha256": hashlib.sha256(raw_bytes).hexdigest(), "bytes": len(raw_bytes)}
    (out / f"original{path.suffix}").write_bytes(raw_bytes)               # preserved exactly as downloaded
    off = raw_bytes.find(b"%PDF")
    norm_path = out / f"{key}.pdf"
    norm_path.write_bytes(raw_bytes[off:])
    rec["normalised"] = {"file": f"{key}/{key}.pdf", "wrapper_bytes_removed": off, "sha256": hashlib.sha256(raw_bytes[off:]).hexdigest()}

    raws = list(load_any(norm_path, type_hint="judgment"))
    raw = raws[0]
    text = raw.text
    (out / "extracted_text.txt").write_text(text, encoding="utf-8")
    exp = cand["expected"]
    low = squash(text)
    head = squash(text[:3000])
    checks = {}
    checks["text_layer"] = {"pass": len(text) > 8000 and raw.extraction in ("pdf_text", "text"), "detail": f"{len(text)} chars, extraction={raw.extraction}, pages={len(raw.pages)}"}
    checks["title_in_header"] = {"pass": all(squash(t) in head for t in exp["title_tokens"]), "detail": exp["title_tokens"]}
    found_dates = [f for f in date_forms(exp["date"]) if squash(f) in low]
    checks["date_in_text"] = {"pass": bool(found_dates), "detail": found_dates[:2] or f"{exp['date']} not found in the document text"}
    bench = {b: squash(b) in low for b in exp["bench"]}
    checks["bench_in_text"] = {"pass": all(bench.values()), "detail": bench}
    checks["case_number_in_text"] = {"pass": squash(exp["case_number"]) in low, "detail": exp["case_number"]}
    cit_in_doc = [c for c in exp.get("citation_in_document", []) if squash(c) in low]
    checks["citation_in_document"] = {"pass": bool(cit_in_doc), "detail": cit_in_doc or "no reporter citation printed in the document; "
                                      "citation taken from secondary sources and NOT verified against the document"}
    tail = " ".join(text[-1500:].split()).lower()
    pg = re.findall(r"Page\s+(\d+)\s+of\s+(\d+)", text)
    pages_ok = bool(pg) and max(int(a) for a, b in pg) == int(pg[0][1])      # JUDIS prints "Page n of N": last page present
    checks["appears_complete"] = {"pass": pages_ok or bool(re.search(r"(dispose|allowed|dismissed|ordered|directions|pronounced|signed reportable|new delhi|"
                                                         r"[0-9]{4}\s*\.?\s*$|j\.\s*$|cji)", tail)), "detail": f"JUDIS page counter {pg[-1] if pg else None}; tail: {tail[-120:]}"}
    # same pipeline as production, dry run
    opts = default_opts(False, "judgment")
    row, records, reason = process_doc(raw, opts)
    if reason or not records:
        checks["pipeline_dry_run"] = {"pass": False, "detail": reason or "no chunks"}
        rec.update(status="failed_verification", checks=checks)
        (out / "record.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        return rec
    paras = [r for r in records if r.get("chunk_kind") == "judgment_para" or r.get("judgment_para")]
    roles = {}
    for r in records:
        roles[r.get("judgment_role") or "none"] = roles.get(r.get("judgment_role") or "none", 0) + 1
    with open(out / "chunks.jsonl", "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps({**r, "staged_source_url": cand["source"]["url"], "staged_source_kind": cand["source"]["kind"],
                                 "staged_file_sha256": rec["original"]["sha256"]}, ensure_ascii=False) + "\n")
    meta_keys = ("court", "court_level", "case_title", "case_number", "decision_date", "citation", "judges", "outcome")
    meta = {k: row.get(k) for k in meta_keys}
    checks["pipeline_dry_run"] = {"pass": True, "detail": f"{len(records)} chunks, {len(paras)} paragraph chunks, roles={roles}"}
    checks["metadata_extracted"] = {"pass": all(meta.get(k) for k in ("court", "case_title", "decision_date")), "detail": meta}
    if meta.get("decision_date"):
        checks["extracted_date_matches_expected"] = {"pass": str(meta["decision_date"])[:10] == exp["date"], "detail": [meta["decision_date"], exp["date"]]}
    dup = corpus.get(key, {})
    checks["not_already_in_corpus"] = {"pass": dup.get("scanned", False) and not dup.get("matching_titles"), "detail": dup}
    rec["pipeline"] = {"chunks": len(records), "paragraph_chunks": len(paras), "roles": roles,
                       "doc_id": row.get("doc_id"), "chunker_hash": opts["chunker_hash"], "metadata": meta}
    rec["checks"] = checks
    hard = ["text_layer", "title_in_header", "date_in_text", "bench_in_text", "case_number_in_text", "appears_complete",
            "pipeline_dry_run", "not_already_in_corpus"]
    rec["verification_passed"] = all(checks[c]["pass"] for c in hard if c in checks)
    rec["unresolved"] = [c for c, v in checks.items() if not v["pass"]]
    rec["status"] = "awaiting_human_approval" if rec["verification_passed"] else "failed_verification"
    (out / "record.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--skip-corpus-scan", action="store_true")
    a = ap.parse_args()
    manifest = json.loads((STAGE / "manifest.json").read_text(encoding="utf-8"))
    cands = [c for c in manifest["candidates"] if not a.only or c["key"] in a.only.split(",")]
    sets = {c["key"]: c["expected"]["title_tokens"] for c in cands}
    corpus = {} if a.skip_corpus_scan else corpus_scan(sets)
    summary = []
    for c in cands:
        r = stage_one(c, corpus)
        summary.append({"key": r["key"], "status": r["status"], "unresolved": r.get("unresolved"),
                        "chunks": (r.get("pipeline") or {}).get("chunks")})
        print(r["key"], r["status"], r.get("unresolved"), flush=True)
    (STAGE / "staging_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
