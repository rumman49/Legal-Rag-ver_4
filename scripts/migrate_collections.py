"""Split the original Chroma collection `chunks` into legal_legislation / legal_regulations / legal_judgments /
legal_other without re-chunking or re-embedding. The original collection is only read.

  python scripts/migrate_collections.py --dry-run    classify + report only
  python scripts/migrate_collections.py --apply      copy ids, vectors, metadata (idempotent: recreates split collections)
  python scripts/migrate_collections.py --verify     check counts, id coverage, vector equality on a sample
  python scripts/migrate_collections.py --rollback   delete the split collections (original untouched)
"""
import argparse
import collections
import hashlib
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import chromadb  # noqa: E402

from app.rag.collections import OTHER, SPLIT, classify  # noqa: E402

from app.core.config import settings  # noqa: E402

# The app's configured index (backend/.env), not a hard-coded path: migrate what the app actually serves.
CHROMA = Path(settings.chroma_persist_path)
ORIGINAL = settings.CHROMA_COLLECTION_NAME
REPORT = ROOT / "data" / "reports" / "collection_migration.md"
PLAN = ROOT / "data" / "reports" / "collection_migration_plan.json"
BATCH = 4000


def chunk_file() -> Path:
    base = Path(settings.CORPUS_DIRECTORY)
    h = json.loads((base / "manifest.json").read_text(encoding="utf8"))["chunker_hash"]
    return base / "chunks" / h / "chunks.jsonl"


def build_plan():
    """chunk_id -> (collection, reason); duplicate chunk_ids -> skipped list. Uses chunk metadata, not text, for typing."""
    plan, skipped, seen = {}, [], {}
    reasons = collections.Counter()
    per_doc = collections.defaultdict(set)
    for line in open(chunk_file(), encoding="utf8"):
        r = json.loads(line)
        cid = r["chunk_id"]
        sig = (r.get("act_title"), r.get("provision_path"), hashlib.sha1((r.get("text") or "").encode("utf8")).hexdigest())
        if sig in seen:                       # identical text for the identical provision: a true duplicate
            skipped.append({"chunk_id": cid, "duplicate_of": seen[sig], "provision": r.get("provision_path")})
            continue
        seen[sig] = cid
        coll, why = classify(r)
        if not (r.get("text") or "").strip():
            coll, why = OTHER, "empty text"
        plan[cid] = (coll, why)
        reasons[(coll, why)] += 1
        per_doc[coll].add(r.get("source_file"))
    return plan, skipped, reasons, per_doc


def write_report(plan, skipped, reasons, per_doc, applied: dict = None, verified: dict = None):
    counts = collections.Counter(c for c, _ in plan.values())
    L = ["# Collection migration report", "", f"Source collection: `{ORIGINAL}` (kept, unmodified)", "",
         "| Collection | Chunks | Documents |", "|---|---|---|"]
    for n in SPLIT:
        L.append(f"| {n} | {counts.get(n, 0)} | {len(per_doc.get(n, ()))} |")
    L += ["", f"Total planned: {len(plan)}; exact duplicates skipped: {len(skipped)}", "", "## Classification reasons", ""]
    for (c, w), n in sorted(reasons.items(), key=lambda x: -x[1]):
        L.append(f"- {c}: {w} — {n}")
    if skipped:
        L += ["", "## Duplicates skipped (first 20)", ""] + [f"- {s['chunk_id']} duplicate of {s['duplicate_of']} ({s['provision']})" for s in skipped[:20]]
    if applied:
        L += ["", "## Applied", "", json.dumps(applied)]
    if verified:
        L += ["", "## Verification", "", json.dumps(verified, indent=1)]
    L += ["", "Notes: judgments collection is empty because the corpus contains no judgments; the acquisition hub",
          "(`app/acquisition`) ingests them into `legal_judgments`. Rollback: `--rollback` deletes only split collections."]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(L), encoding="utf8")


def apply(client, plan, dup_ids=frozenset()):
    orig = client.get_collection(ORIGINAL)
    for n in SPLIT:
        try:
            client.delete_collection(n)
        except Exception:
            pass
    targets = {n: client.create_collection(n, metadata=orig.metadata or {"hnsw:space": "l2"}) for n in SPLIT}
    total = orig.count()
    done = collections.Counter()
    # Fetch by id batches: offset paging over 1.2M rows gets slower with every page.
    all_ids = orig.get(include=[])["ids"]
    print(f"  {len(all_ids)} ids read", flush=True)
    for off in range(0, total, BATCH):
        g = orig.get(ids=all_ids[off:off + BATCH], include=["embeddings", "metadatas"])
        buckets = collections.defaultdict(lambda: ([], [], []))
        for cid, emb, meta in zip(g["ids"], g["embeddings"], g["metadatas"]):
            if cid not in plan:
                if cid in dup_ids:
                    continue                  # exact duplicate of a kept chunk: not copied
                # Added to Chroma after the chunk file was written (API uploads): classify from Chroma metadata.
                plan[cid] = classify({"document_type": (meta or {}).get("document_type"),
                                      "act_title": (meta or {}).get("act_title") or (meta or {}).get("act_name")})
            coll, why = plan[cid]
            m = dict(meta or {})
            m["legal_collection"] = coll
            m["migrated_from"] = ORIGINAL
            ids, embs, metas = buckets[coll]
            ids.append(cid); embs.append(emb); metas.append(m)
        for coll, (ids, embs, metas) in buckets.items():
            targets[coll].add(ids=ids, embeddings=embs, metadatas=metas)
            done[coll] += len(ids)
        print(f"  copied {min(off + BATCH, total)}/{total}", flush=True)
    return dict(done)


def verify(client, plan):
    orig = client.get_collection(ORIGINAL)
    res = {"original_count": orig.count(), "planned": len(plan), "collections": {}}
    all_ids = set()
    for n in SPLIT:
        c = client.get_collection(n)
        ids = set(c.get(include=[])["ids"]) if c.count() else set()
        extra = [i for i in ids if i not in plan]      # uploaded via API after the chunk file was written
        for i in extra:
            plan[i] = (n, "chroma-only")
        res["chroma_only_ids"] = res.get("chroma_only_ids", 0) + len(extra)
        res["collections"][n] = c.count()
        res["overlap_between_collections"] = res.get("overlap_between_collections", 0) + len(ids & all_ids)
        all_ids |= ids
    res["ids_match_plan"] = all_ids == set(plan)
    res["sum_ok"] = sum(res["collections"].values()) == len(plan)
    sample = random.Random(7).sample(sorted(all_ids), min(300, len(all_ids)))
    o = orig.get(ids=sample, include=["embeddings", "metadatas"])
    om = {i: (e, m) for i, e, m in zip(o["ids"], o["embeddings"], o["metadatas"])}
    bad = 0
    for n in SPLIT:
        c = client.get_collection(n)
        if not c.count():
            continue
        s = [i for i in sample if plan[i][0] == n]
        if not s:
            continue
        g = c.get(ids=s, include=["embeddings", "metadatas"])
        for i, e, m in zip(g["ids"], g["embeddings"], g["metadatas"]):
            oe, omd = om[i]
            if max(abs(a - b) for a, b in zip(e, oe)) > 1e-6 or any(m.get(k) != v for k, v in (omd or {}).items()):
                bad += 1
    res["sample_checked"] = len(sample)
    res["sample_mismatches"] = bad
    res["verified"] = bool(res["ids_match_plan"] and res["sum_ok"] and bad == 0 and res["overlap_between_collections"] == 0)
    return res


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    for f in ("dry-run", "apply", "verify", "rollback"):
        g.add_argument(f"--{f}", action="store_true")
    a = ap.parse_args()
    client = chromadb.PersistentClient(str(CHROMA))
    marker = CHROMA / "split_ready.json"
    if a.rollback or a.apply:
        marker.unlink(missing_ok=True)       # a split under construction (or removed) must not be queried
    if a.rollback:
        for n in SPLIT:
            try:
                client.delete_collection(n)
                print("deleted", n)
            except Exception:
                pass
        return
    plan, skipped, reasons, per_doc = build_plan()
    if a.dry_run:
        write_report(plan, skipped, reasons, per_doc)
        print(collections.Counter(c for c, _ in plan.values()), "dups", len(skipped), "->", REPORT)
        return
    applied = None
    if a.apply:
        applied = apply(client, plan, {x['chunk_id'] for x in skipped})
    v = verify(client, plan)
    write_report(plan, skipped, reasons, per_doc, applied, v)
    if v["verified"]:
        marker.write_text(json.dumps({"verified": True, "collections": v["collections"]}), encoding="utf8")
    print(json.dumps(v, indent=1), "\nreport:", REPORT)
    sys.exit(0 if v["verified"] else 1)


if __name__ == "__main__":
    main()
