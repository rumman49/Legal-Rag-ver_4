"""HUMAN-ONLY step: approve a staged judgment and ingest it into the production index.

This script is deliberately not run by any automated process. It refuses to proceed unless
  * the staged record exists and its automated verification passed (status == awaiting_human_approval),
  * a named human approver is given, and the approver confirms they have compared the staged text with the source
    (and, where the record lists unresolved checks such as 'citation_in_document', that they resolved them),
  * the original file's sha256 still matches the record.
It writes the approval into the record (who, when, what was checked) BEFORE ingesting, and uses the existing ingestion path
(app.corpus_build.live_ingest.ingest_raw_docs): the same Chroma collection, the same embedding function, deterministic chunk
ids, so running it twice updates rather than duplicates.

  .venv\\Scripts\\python.exe scripts/approve_staged_judgment.py KEY --approver "Full Name" \\
        --verified-against "<URL or reporter>" --citation "(1997) 1 SCC 416" --confirm
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
STAGE = ROOT / "data" / "staging" / "judgments"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("key")
    ap.add_argument("--approver", required=True, help="Full name of the human who verified the document")
    ap.add_argument("--verified-against", required=True, help="Source the approver compared the text with")
    ap.add_argument("--citation", default="", help="Reporter citation the approver verified (recorded on every chunk)")
    ap.add_argument("--confirm", action="store_true", help="Required: states that a human performed the verification")
    a = ap.parse_args()
    rec_path = STAGE / a.key / "record.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    if not a.confirm or len(a.approver.strip().split()) < 2:
        sys.exit("Refused: a human must confirm (--confirm) and give their full name (--approver).")
    if rec.get("status") != "awaiting_human_approval" or not rec.get("verification_passed"):
        sys.exit(f"Refused: record status is {rec.get('status')!r}; only a staged record that passed automated verification can be approved.")
    original = STAGE / (rec["original"]["file"])
    if hashlib.sha256(original.read_bytes()).hexdigest() != rec["original"]["sha256"]:
        sys.exit("Refused: the original file no longer matches its recorded checksum.")
    rec["approval"] = {"approver": a.approver.strip(), "approved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "verified_against": a.verified_against, "citation_verified": a.citation or None,
                       "unresolved_at_approval": rec.get("unresolved", [])}
    rec["status"] = "approved_ingesting"
    rec_path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")

    from app.corpus_build.live_ingest import ingest_raw_docs
    from app.corpus_build.loaders import load_any
    norm = STAGE / rec["normalised"]["file"]
    extra = {"source_url": rec["source"]["url"], "source_kind": rec["source"]["kind"], "retrieval_date": rec["source"]["retrieved_on"],
             "doc_checksum": rec["original"]["sha256"], "ingestion_status": "ingested", "version": 1, "version_status": "current",
             "verified_by": a.approver.strip(), "human_verified": True}
    if a.citation:
        extra["citation"] = a.citation
    raws = list(load_any(norm, type_hint="judgment"))
    report = ingest_raw_docs(raws, type_hint="judgment", extra_meta={r.source_file: extra for r in raws})
    rec["ingestion"] = {"chunks_added": report["chunks_added"], "documents": [{k: d[k] for k in ("doc_id", "title", "chunks")} for d in report["documents"]],
                        "skipped": report["skipped"]}
    rec["status"] = "ingested" if report["documents"] else "ingest_failed"
    rec_path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
    try:
        from app.api.routes import invalidate_corpus_cache, reset_retrieval_caches
        invalidate_corpus_cache()
        reset_retrieval_caches()
    except Exception as e:                      # the server process refreshes its own caches on its next reload
        print("cache refresh skipped:", e)
    print(rec["status"], rec["ingestion"])


if __name__ == "__main__":
    main()
