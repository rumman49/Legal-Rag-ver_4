"""Corpus build CLI: load -> clean -> classify -> regex metadata -> segment -> chunk -> write.

Output (default data/build/, never the live data/ corpus unless --out says so):
  manifest.json                     chunker_hash + per-file stats (same shape corpus_store reads)
  chunks/<chunker_hash>/chunks.jsonl
  documents/documents.jsonl         one row per document: all metadata + amendment footnotes
  reports/build_report.json|.md     counts by type/jurisdiction, skipped files with reasons
"""
import argparse
import hashlib
import json
import logging
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.corpus_build.chunker import SCHEMA_VERSION, chunk_document
from app.corpus_build.cleaner import clean_text, quality, strip_footnote_markers
from app.corpus_build.loaders import SUPPORTED, RawDoc, load_any
from app.corpus_build.metadata import DOC_TYPES, classify, extract_all, normalize_identity
from app.corpus_build.segmenter import segment

logger = logging.getLogger("corpus_build")

_VOCAB: frozenset = frozenset()


def chunker_hash(max_chars: int, min_chars: int, card: bool) -> str:
    h = hashlib.sha1(f"{SCHEMA_VERSION}|{max_chars}|{min_chars}|{card}".encode())
    for f in sorted(Path(__file__).parent.glob("*.py")):
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def assign_pages(records: List[Dict], raw: RawDoc) -> None:
    """For PDFs: page_start/page_end by locating each chunk's first and last words in the raw pages."""
    if not raw.pages:
        return
    bounds = raw.pages + [len(raw.text)]
    pages = [_norm(raw.text[bounds[i]:bounds[i + 1]]) for i in range(len(raw.pages))]

    def find(probe: str, start: int = 0) -> Optional[int]:
        if len(probe) < 12:
            return None
        for i in range(start, len(pages)):
            if probe in pages[i]:
                return i + 1
        return None

    last = 0
    for r in records:
        if r.get("chunk_kind") == "card":
            continue
        t = _norm(r["text"])
        ps = find(t[:40], max(last - 1, 0)) or find(t[:40])
        pe = find(t[-40:], (ps or 1) - 1) if ps else None
        if ps:
            r["page_start"], r["page_end"] = ps, pe or ps
            last = ps


def process_doc(raw: RawDoc, opts: Dict) -> Tuple[Optional[Dict], List[Dict], Optional[str]]:
    """Returns (document row, chunk records, skip reason)."""
    given = dict(raw.given)
    is_ocr = raw.extraction in ("ocr", "mixed") or opts.get("ocr_text")
    cleaned = clean_text(raw.text, ocr=bool(is_ocr), raw_pdf=bool(raw.pages), pages=len(raw.pages),
                         title=given.get("title") or "")
    text = strip_footnote_markers(cleaned.text)

    q = quality(text, _VOCAB)
    if q["words"] < opts["min_words"]:
        return None, [], f"too little text ({q['words']} words)"
    if q["wordlike"] < 0.6:
        return None, [], f"garbled text (wordlike {q['wordlike']})"
    if _VOCAB and q["vocab_share"] < opts["min_vocab_share"]:
        return None, [], f"low legal-English share ({q['vocab_share']})"

    doc_type = given.get("document_type") or classify(text, opts.get("type_hint"))
    if doc_type not in DOC_TYPES:          # JSON "type": "Judgement" / "Acts" -> canonical
        doc_type = classify(text, doc_type)
    given["document_type"] = doc_type

    from_filename = given.pop("title_from_filename", False)
    meta: Dict = {**given, **extract_all(text, doc_type, given)}
    if doc_type == "judgment" and (from_filename or not given.get("title")) and meta.get("case_title"):
        meta["title"] = meta["case_title"]
    elif from_filename and meta.get("short_title"):
        meta["title"] = meta["short_title"]
    meta["title"] = meta.get("title") or meta.get("short_title") or given.get("record_title") or raw.source_file
    meta = normalize_identity(meta)
    doc_type = meta["document_type"]
    meta.setdefault("status", "in_force" if doc_type != "judgment" else "decided")
    if cleaned.amended_by:
        meta["amended_by"] = "; ".join(cleaned.amended_by)
    meta["extraction"] = raw.extraction if not opts.get("ocr_text") else "ocr"
    meta["source_file"] = raw.source_file
    content_hash = hashlib.sha1(_norm(text).encode()).hexdigest()
    meta["doc_id"] = hashlib.sha1(
        f"{meta.get('jurisdiction')}|{doc_type}|{meta['title']}|{content_hash}".encode()).hexdigest()[:12]

    provs = raw.provisions if raw.provisions else segment(text, doc_type)
    records = chunk_document(meta, provs, opts["chunker_hash"], opts["max_chars"], opts["min_chars"],
                             with_card=opts["card"])
    assign_pages(records, raw)

    numbered = [p for p in provs if p.number and p.kind not in ("para", "header")]
    meta["provisions_numbered"] = len(numbered)
    meta["provisions_headed"] = sum(bool(p.heading) for p in numbered)
    doc_row = {**meta, "content_hash": content_hash, "chars": len(text), "provisions": len(provs),
               "chunks": len(records), "footnotes": cleaned.footnotes, "removed": dict(cleaned.removed),
               "ocr_pages": raw.ocr_pages, "warnings": raw.warnings, "quality": q}
    return doc_row, records, None


_SIDECAR: Dict[str, Dict[str, Dict]] = {}
FILE_SUFFIX_RE = re.compile(r"_(?:EN|HI|ENG|HIN)$", re.I)


def get_sidecar(path: Optional[str], key: str) -> Dict[str, Dict]:
    """Official metadata shipped next to a dataset (e.g. judgments/sc/selected.jsonl), indexed by the key
    field and by the stem of any *.pdf/*.txt path in the record. Loaded once per worker process."""
    if not path:
        return {}
    if path in _SIDECAR:
        return _SIDECAR[path]
    from app.corpus_build.loaders import iter_json_records, map_record
    index: Dict[str, Dict] = {}
    for rec in iter_json_records(Path(path)):
        meta = map_record(rec, require_text=False) or {}
        meta.pop("text", None)
        keys = {str(rec.get(key) or "")}
        for v in rec.values():
            if isinstance(v, str) and re.search(r"\.(?:pdf|txt|html?|md)$", v, re.I):
                keys.add(Path(v).stem)
        for k in keys:
            k = FILE_SUFFIX_RE.sub("", k).lower()
            if k:
                index[k] = meta
    _SIDECAR[path] = index
    logger.info(f"Sidecar metadata: {len(index)} keys from {path}")
    return index


def apply_sidecar(raw: RawDoc, path: Path, sidecar: Dict[str, Dict]) -> None:
    """Official metadata wins over anything derived from the filename or guessed by regex later."""
    meta = sidecar.get(FILE_SUFFIX_RE.sub("", path.stem).lower())
    if not meta:
        raw.warnings.append("no sidecar metadata for this file")
        return
    for k, v in meta.items():
        if v not in (None, "", []):
            raw.given[k] = v
    if meta.get("title"):
        raw.given.pop("title_from_filename", None)
        if (raw.given.get("document_type") or "").startswith("judg") and not meta.get("case_title"):
            raw.given["case_title"] = meta["title"]


def process_file(path: str, opts: Dict) -> List[Tuple[Optional[Dict], List[Dict], Optional[str], str]]:
    global _VOCAB
    if opts.get("vocab_path") and not _VOCAB:
        _VOCAB = frozenset(w.strip().lower() for w in Path(opts["vocab_path"]).read_text(encoding="utf-8").split())
    p = Path(path)
    out = []
    sidecar = get_sidecar(opts.get("sidecar_path"), opts.get("sidecar_key") or "id")
    try:
        for raw in load_any(p, ocr=opts["ocr"], text_field=opts.get("text_field"), type_hint=opts.get("type_hint")):
            if sidecar:
                apply_sidecar(raw, p, sidecar)
            try:
                row, recs, reason = process_doc(raw, opts)
            except Exception as e:  # one bad record must not sink a whole JSONL file
                row, recs, reason = None, [], f"error: {type(e).__name__}: {e}"
            out.append((row, recs, reason, raw.source_file))
    except Exception as e:
        out.append((None, [], f"load error: {type(e).__name__}: {e}", p.name))
    return out


def iter_inputs(inputs: List[str], include: Optional[str], states: List[str], kinds: List[str],
                prefer_md: bool) -> List[str]:
    files: List[Path] = []
    for inp in inputs:
        p = Path(inp)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files.extend(f for f in p.rglob(include or "*") if f.is_file() and f.suffix.lower() in SUPPORTED)
    if states:
        wanted = {s.lower() for s in states}
        files = [f for f in files if wanted & {x.lower() for x in f.parts}]
    if kinds:
        wanted = {k.lower() for k in kinds}
        files = [f for f in files if f.parent.name.lower() in wanted]
    if prefer_md:
        # India Code pairs: X.pdf + X.md -> keep the .md (already cleaned text, same content).
        mds = {f.with_suffix("") for f in files if f.suffix.lower() == ".md"}
        files = [f for f in files if not (f.suffix.lower() == ".pdf" and f.with_suffix("") in mds)]
    # Exact duplicates keep the first file seen, so descriptive names go first: "The Banking Laws (Amendment)
    # Act, 1983" beats "Act Amendments 617112 (1976)".
    def low_info(f: Path) -> bool:
        stem = f.stem
        return bool(re.match(r"^(?:Act Amendments|Notification|Rules?|Orders?|Circular|Schedule)\s*[\d\s()]*$", stem, re.I)) \
            or sum(c.isdigit() for c in stem) > 0.4 * max(len(stem), 1)
    files = sorted(set(files), key=lambda f: (low_info(f), str(f)))
    # India Code's manifest/status files are not documents.
    return [str(f) for f in files if f.name not in ("manifest.jsonl", "catalog.jsonl", "status.jsonl")]


STATUTE_TYPES = {"act", "constitution", "rule", "regulation", "ordinance", "amendment_act", "repeal_act", "statute"}


def _title_key(title: str) -> str:
    t = re.sub(r"\[\d+\]|\(\d{4}\)\s*$", "", title or "").lower()
    t = re.sub(r"^\s*the\s+", "", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def resolve_near_duplicates(out: Path, chash: str) -> List[Dict]:
    """Second pass over the written corpus for statutes (exact duplicates were already dropped):

    1. Copies of one instrument (same type, jurisdiction, title, year) from different source files: keep the
       best segmented copy (most provisions, headed provisions counting double), drop the rest.
    2. Central acts that India Code re-files under a state/UT ("The Police Act, 1861" under Andaman): when the
       same title exists as Central and the copy's title does not name its state, drop the copy, so one
       central act cannot fill the results twenty times.
    Rewrites documents.jsonl and chunks.jsonl without the dropped documents. Returns what was dropped.
    """
    doc_path = out / "documents" / "documents.jsonl"
    chunk_path = out / "chunks" / chash / "chunks.jsonl"
    rows = [json.loads(l) for l in open(doc_path, encoding="utf-8")]
    groups: Dict[Tuple, List[Dict]] = defaultdict(list)
    central_titles = set()
    for r in rows:
        if r["document_type"] not in STATUTE_TYPES:
            continue
        key = _title_key(r.get("title", ""))
        if len(key) < 12:
            continue
        groups[(r["document_type"], r.get("jurisdiction"), key, r.get("act_year"))].append(r)
        if r.get("jurisdiction") == "Central":
            central_titles.add((r["document_type"], key, r.get("act_year")))

    def score(r):
        return (r.get("provisions_numbered", 0) + r.get("provisions_headed", 0), r.get("chars", 0))

    drop: Dict[str, Dict] = {}
    for key, members in groups.items():
        if len(members) > 1:
            best = max(members, key=score)
            for m in members:
                if m is not best:
                    drop[m["doc_id"]] = {**m, "reason": f"near-duplicate of {best['source_file']} (fewer provisions)"}
    for r in rows:
        j = r.get("jurisdiction")
        if r["document_type"] in STATUTE_TYPES and j and j != "Central" and r["doc_id"] not in drop:
            key = _title_key(r.get("title", ""))
            if (r["document_type"], key, r.get("act_year")) in central_titles and j.lower() not in key:
                drop[r["doc_id"]] = {**r, "reason": "central act re-filed under a state (Central copy kept)"}
    if not drop:
        return []

    kept_rows = [r for r in rows if r["doc_id"] not in drop]
    with open(doc_path, "w", encoding="utf-8") as f:
        for r in kept_rows:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    tmp = chunk_path.with_suffix(".tmp")
    with open(chunk_path, encoding="utf-8") as src, open(tmp, "w", encoding="utf-8") as dst:
        for line in src:
            if json.loads(line)["doc_id"] not in drop:
                dst.write(line)
    tmp.replace(chunk_path)
    return [{"source_file": d["source_file"], "reason": d["reason"], "chunks": d["chunks"],
             "document_type": d["document_type"], "jurisdiction": d.get("jurisdiction")} for d in drop.values()]


def write_report(out: Path, stats: Dict, skipped: List[Dict], elapsed: float) -> None:
    (out / "reports").mkdir(parents=True, exist_ok=True)
    (out / "reports" / "build_report.json").write_text(
        json.dumps({**stats, "skipped": skipped, "seconds": round(elapsed, 1)}, indent=2, default=str), encoding="utf-8")
    lines = [f"# Corpus build {stats['chunker_hash']}", "",
             f"- Files: {stats['files']}", f"- Documents kept: {stats['documents']}",
             f"- Chunks: {stats['chunks']}", f"- Duplicates dropped: {stats['duplicates']}",
             f"- Near-duplicate statutes dropped: {stats.get('near_duplicates', 0)}",
             f"- Skipped: {len(skipped)}", f"- Time: {elapsed:.0f}s", "", "## By document type", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(stats["by_type"].items(), key=lambda kv: -kv[1])]
    lines += ["", "## By jurisdiction", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(stats["by_jurisdiction"].items(), key=lambda kv: -kv[1])]
    lines += ["", "## Skip reasons", ""]
    lines += [f"- {k}: {v}" for k, v in Counter(s["reason"].split(" (")[0] for s in skipped).most_common()]
    (out / "reports" / "build_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build the RAG chunk corpus from laws, notifications and judgments.")
    ap.add_argument("inputs", nargs="*", help="Files or folders (.md .txt .json .jsonl .pdf)")
    ap.add_argument("--indiacode", metavar="ROOT",
                    help="India Code from the india-code-en project's API cache (see corpus_build/indiacode.py)")
    ap.add_argument("--indiacode-no-laws", action="store_true",
                    help="With --indiacode: only acts built from section records, not the laws/*.md PDF text")
    ap.add_argument("--out", default="data/build", help="Output corpus folder (default: data/build)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--type", dest="type_hint", help="Force a document type, e.g. judgment, act, notification")
    ap.add_argument("--text-field", help="JSON field holding the text, if not one of the usual names")
    ap.add_argument("--ocr", choices=["auto", "force", "off"], default="auto",
                    help="PDF pages without a text layer: OCR them (auto), OCR every page (force), or skip (off)")
    ap.add_argument("--ocr-text", action="store_true", help="Inputs are OCR output: apply OCR repairs when cleaning")
    ap.add_argument("--include", help="Glob for files inside folders, e.g. '*.md'")
    ap.add_argument("--state", action="append", default=[], help="Only these India Code state folders (repeatable)")
    ap.add_argument("--kind", action="append", default=[], help="Only these India Code kind folders, e.g. Acts (repeatable)")
    ap.add_argument("--keep-pdf-pairs", action="store_true", help="Also ingest X.pdf when X.md exists")
    ap.add_argument("--max-chars", type=int, default=1500, help="Max chunk size (~350 tokens at 1500)")
    ap.add_argument("--min-chars", type=int, default=300)
    ap.add_argument("--no-card", action="store_true", help="Skip the per-document overview chunk")
    ap.add_argument("--min-words", type=int, default=25)
    ap.add_argument("--vocab", help="Word list for the legal-English quality gate (e.g. legal_vocab.txt)")
    ap.add_argument("--min-vocab-share", type=float, default=0.6)
    ap.add_argument("--limit", type=int, help="Stop after this many files (for trial runs)")
    ap.add_argument("--sidecar", help="JSON/JSONL of official metadata for the input files (e.g. judgments/sc/selected.jsonl)")
    ap.add_argument("--sidecar-key", default="id", help="Sidecar field matched against file names (default: id)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    files = iter_inputs(args.inputs, args.include, args.state, args.kind, not args.keep_pdf_pairs)
    if args.limit:
        files = files[:args.limit]
    if not files and not args.indiacode:
        logger.error("No input files found.")
        return 1

    chash = chunker_hash(args.max_chars, args.min_chars, not args.no_card)
    opts = {"ocr": args.ocr, "ocr_text": args.ocr_text, "type_hint": args.type_hint, "text_field": args.text_field,
            "max_chars": args.max_chars, "min_chars": args.min_chars, "card": not args.no_card,
            "min_words": args.min_words, "vocab_path": args.vocab, "min_vocab_share": args.min_vocab_share,
            "chunker_hash": chash, "sidecar_path": args.sidecar, "sidecar_key": args.sidecar_key}

    out = Path(args.out)
    chunk_dir = out / "chunks" / chash
    chunk_dir.mkdir(parents=True, exist_ok=True)
    (out / "documents").mkdir(parents=True, exist_ok=True)
    logger.info(f"{len(files)} files -> {chunk_dir} (workers={args.workers})")

    t0 = time.time()
    seen_hashes: Dict[str, str] = {}
    stats = {"chunker_hash": chash, "files": len(files), "documents": 0, "chunks": 0, "duplicates": 0,
             "by_type": Counter(), "by_jurisdiction": Counter()}
    skipped: List[Dict] = []
    manifest_files: Dict[str, Dict] = {}

    with open(chunk_dir / "chunks.jsonl", "w", encoding="utf-8") as fc, \
            open(out / "documents" / "documents.jsonl", "w", encoding="utf-8") as fd:

        def consume(results):
            for row, recs, reason, src in results:
                if reason:
                    skipped.append({"source_file": src, "reason": reason})
                    continue
                if row["content_hash"] in seen_hashes:
                    stats["duplicates"] += 1
                    skipped.append({"source_file": src, "reason": f"duplicate of {seen_hashes[row['content_hash']]}"})
                    continue
                seen_hashes[row["content_hash"]] = src
                for r in recs:
                    fc.write(json.dumps({k: v for k, v in r.items() if v is not None}, ensure_ascii=False) + "\n")
                fd.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                stats["documents"] += 1
                stats["chunks"] += len(recs)
                stats["by_type"][row["document_type"]] += 1
                stats["by_jurisdiction"][row.get("jurisdiction") or "unknown"] += 1
                manifest_files[src] = {"doc_id": row["doc_id"], "document_type": row["document_type"],
                                       "jurisdiction": row.get("jurisdiction"), "chunks": len(recs),
                                       "provisions": row["provisions"], "extraction": row["extraction"]}

        done = 0
        if args.workers <= 1:
            for f in files:
                consume(process_file(f, opts))
                done += 1
                if done % 500 == 0:
                    logger.info(f"{done}/{len(files)} files, {stats['chunks']} chunks")
        else:
            with ProcessPoolExecutor(max_workers=args.workers) as ex:
                futs = {ex.submit(process_file, f, opts): f for f in files}
                for fut in as_completed(futs):
                    try:
                        consume(fut.result())
                    except Exception as e:
                        skipped.append({"source_file": Path(futs[fut]).name, "reason": f"worker error: {e}"})
                    done += 1
                    if done % 500 == 0:
                        logger.info(f"{done}/{len(files)} files, {stats['chunks']} chunks")

        if args.indiacode:
            from app.corpus_build.indiacode import process_all
            n = 0
            for res in process_all(args.indiacode, opts, args.workers, not args.indiacode_no_laws, args.state):
                consume([res])
                n += 1
                if n % 1000 == 0:
                    logger.info(f"India Code: {n} documents, {stats['chunks']} chunks")
            stats["files"] += n

    dropped = resolve_near_duplicates(out, chash)
    for d in dropped:
        manifest_files.pop(d["source_file"], None)
        skipped.append(d)
        stats["documents"] -= 1
        stats["chunks"] -= d["chunks"]
        stats["near_duplicates"] = stats.get("near_duplicates", 0) + 1
        stats["by_type"][d["document_type"]] -= 1
        stats["by_jurisdiction"][d.get("jurisdiction") or "unknown"] -= 1

    manifest = {"corpus_snapshot": date.today().isoformat(), "chunker_hash": chash,
                "schema_version": SCHEMA_VERSION, "files": manifest_files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    elapsed = time.time() - t0
    write_report(out, stats, skipped, elapsed)
    logger.info(f"Done: {stats['documents']} documents, {stats['chunks']} chunks, {len(skipped)} skipped, "
                f"{stats['duplicates']} duplicates in {elapsed:.0f}s. Report: {out / 'reports' / 'build_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
