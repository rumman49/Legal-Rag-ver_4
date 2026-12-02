"""Embeds a corpus built by build_corpus.py into a Chroma collection the app can query.

    .venv\\Scripts\\python.exe embed_corpus.py data/build --batch 64

Writes <corpus>/indexes/full/chroma (collection "chunks"): vectors + filterable metadata, no text, ids =
chunk_id, exactly like the live index. Resumable: chunk ids already in the collection are skipped.
To switch the app over, set in backend/.env:
    CORPUS_DIRECTORY=<corpus>
    CHROMA_PERSIST_DIRECTORY=<corpus>/indexes/full/chroma
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

# Scalar metadata Chroma keeps for filtering (text and long fields stay in chunks.jsonl).
META_FIELDS = (
    "doc_id", "document_type", "status", "jurisdiction", "act_year", "act_number", "section_no", "article_no",
    "rule_no", "regulation_no", "chapter_no", "schedule", "chunk_kind", "parent_act", "parent_act_year",
    "issued_date", "court", "court_level", "decision_date", "decision_year", "judgment_role", "source_file",
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", help="Folder with manifest.json from build_corpus.py")
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--chroma", help="Chroma directory (default: <corpus>/indexes/full/chroma)")
    args = ap.parse_args()

    import chromadb
    from app.rag.chroma_manager import get_embedding_function

    corpus = Path(args.corpus)
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    chunks = corpus / "chunks" / manifest["chunker_hash"] / "chunks.jsonl"
    chroma_dir = Path(args.chroma) if args.chroma else corpus / "indexes" / "full" / "chroma"
    chroma_dir.mkdir(parents=True, exist_ok=True)

    client = chromadb.PersistentClient(path=str(chroma_dir))
    col = client.get_or_create_collection("chunks")   # default L2 space, same as the live index
    emb = get_embedding_function()

    existing = set()
    offset = 0
    while True:
        got = col.get(limit=20000, offset=offset, include=[])["ids"]
        existing.update(got)
        offset += len(got)
        if len(got) < 20000:
            break
    print(f"{len(existing)} chunks already embedded in {chroma_dir}")

    ids, texts, metas = [], [], []
    done, t0 = 0, time.time()

    def flush():
        nonlocal ids, texts, metas, done
        if not ids:
            return
        col.add(ids=ids, embeddings=emb.embed_documents(texts), metadatas=metas)
        done += len(ids)
        rate = done / max(time.time() - t0, 1e-6)
        print(f"  {done} embedded ({rate:.1f}/s)", flush=True)
        ids, texts, metas = [], [], []

    with open(chunks, encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec["chunk_id"] in existing:
                continue
            ids.append(rec["chunk_id"])
            # Same passage format the app's index uses: "passage: {heading_context}\n{text}".
            texts.append(f"{rec.get('heading_context') or ''}\n{rec['text']}".strip())
            metas.append({k: rec[k] for k in META_FIELDS
                          if isinstance(rec.get(k), (str, int, float, bool)) and rec.get(k) != ""}
                         or {"chunk_kind": "provision"})
            if len(ids) >= args.batch:
                flush()
    flush()
    print(f"Done: {done} new chunks, collection size {col.count()}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
