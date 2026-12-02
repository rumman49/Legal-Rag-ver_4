"""Live ingestion into the running app's index (uploads and direct API records).

Uses exactly the same clean -> classify -> regex metadata -> segment -> chunk path as build_corpus.py, so a
document added through the API is indistinguishable from one built offline. Chunks are upserted into the
live Chroma collection with their text and app-normalized metadata (chunk_type="parent", which is how
rag/corpus_store.py finds uploaded chunks). Chunk ids are deterministic, so re-sending a document updates
it instead of duplicating it.
"""
import logging
from typing import Dict, List

from app.corpus_build.build import chunker_hash, process_doc
from app.corpus_build.loaders import RawDoc

logger = logging.getLogger(__name__)

EMBED_BATCH = 64


def default_opts(ocr_text: bool = False, type_hint=None) -> Dict:
    return {"ocr": "auto", "ocr_text": ocr_text, "type_hint": type_hint, "text_field": None,
            "max_chars": 1500, "min_chars": 300, "card": True, "min_words": 25, "vocab_path": None,
            "min_vocab_share": 0.0, "chunker_hash": chunker_hash(1500, 300, True)}


def _chroma_meta(rec: Dict, extra: Dict = None) -> Dict:
    from app.rag.corpus_store import _normalize
    meta = _normalize(rec)
    meta["chunk_type"] = "parent"
    meta["source"] = "upload"
    meta.update(extra or {})
    return {k: v for k, v in meta.items() if isinstance(v, (str, int, float, bool)) and v != ""}


def ingest_raw_docs(raw_docs: List[RawDoc], ocr_text: bool = False, type_hint=None,
                    extra_meta: Dict[str, Dict] = None) -> Dict:
    """Processes and indexes documents. Returns a per-document report; never raises for one bad document.

    `extra_meta` maps raw.source_file -> metadata merged into every chunk (source_url, checksum, version, ...).
    Chunks go to the original collection and, once the split collections exist, to the one their type selects.
    """
    from app.rag import collections as C
    from app.rag.chroma_manager import get_embedding_function, get_vectorstore

    opts = default_opts(ocr_text, type_hint)
    collection = get_vectorstore()._collection
    emb = get_embedding_function()
    report = {"documents": [], "skipped": [], "chunks_added": 0}

    for raw in raw_docs:
        try:
            row, records, reason = process_doc(raw, opts)
        except Exception as e:
            logger.exception("Processing failed for %s", raw.source_file)
            report["skipped"].append({"source": raw.source_file, "reason": f"error: {type(e).__name__}: {e}"})
            continue
        if reason:
            report["skipped"].append({"source": raw.source_file, "reason": reason})
            continue
        for i in range(0, len(records), EMBED_BATCH):
            batch = records[i:i + EMBED_BATCH]
            # Same passage format as the offline index: "passage: {heading_context}\n{text}".
            vectors = emb.embed_documents([f"{r.get('heading_context') or ''}\n{r['text']}".strip() for r in batch])
            extra = (extra_meta or {}).get(raw.source_file)
            metas = [_chroma_meta(r, extra) for r in batch]
            ids = [r["chunk_id"] for r in batch]
            texts = [r["text"] for r in batch]
            collection.upsert(ids=ids, embeddings=vectors, documents=texts, metadatas=metas)
            if C.split_ready():
                by = {}
                for j, r in enumerate(batch):
                    by.setdefault(C.classify(r)[0], []).append(j)
                for name, js in by.items():
                    split = C._client().get_or_create_collection(name, metadata=collection.metadata or None)
                    split.upsert(ids=[ids[j] for j in js], embeddings=[vectors[j] for j in js],
                                 documents=[texts[j] for j in js],
                                 metadatas=[{**metas[j], "legal_collection": name} for j in js])
                C.split_ready(refresh=True)
        report["chunks_added"] += len(records)
        report["documents"].append({
            "source": raw.source_file, "doc_id": row["doc_id"], "title": row.get("title"),
            "chunk_ids": [r["chunk_id"] for r in records], "document_type": row.get("document_type"), "jurisdiction": row.get("jurisdiction"),
            "chunks": len(records), "provisions": row.get("provisions"), "extraction": row.get("extraction"),
            "warnings": row.get("warnings") or [],
            "metadata": {k: row.get(k) for k in (
                "act_year", "act_number", "status", "parent_act", "notification_no", "gazette_ref", "issued_date",
                "court", "court_level", "case_title", "case_number", "decision_date", "citation", "judges", "outcome",
            ) if row.get(k) not in (None, "")},
        })
    return report
