"""In-memory BM25 over the corpus chunks, stored as compact arrays.

rank_bm25 keeps one dict per document, which costs roughly a gigabyte at this corpus size (~72k parents,
~137 MB of text). Postings here are two typed arrays per term, so the index stays in the tens of megabytes.
"""
import hashlib
import heapq
import logging
import math
import os
import pickle
import re
import threading
import time
from array import array
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from langchain_core.documents import Document

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[a-z0-9]+|[ऀ-ॿ]+")
STOPWORDS = frozenset(
    "a an and are as at be been by for from has have had in is it its of on or shall may any such "
    "the to was were will with who whoever which this that these those under if not".split()
)
# Terms in more than this share of documents carry almost no signal and make scoring slow.
MAX_DF_SHARE = 0.5
CACHE_VERSION = 1       # bump when the cached layout changes


def tokenize(text: str) -> List[str]:
    """Lowercase word tokens. Keeps section numbers and suffixes such as '65b' and '103a'."""
    out = []
    for m in TOKEN_RE.finditer(text.lower()):
        tok = m.group(0)
        if tok in STOPWORDS:
            continue
        if len(tok) > 1 or tok.isdigit():
            out.append(tok)
    return out


class SparseBM25:
    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.vocab: Dict[str, int] = {}
        self.post_docs: List[array] = []
        self.post_tf: List[array] = []
        self.doc_len = array("I")
        self.avgdl = 1.0
        self.docs: List[Document] = []

    def build(self, docs: List[Document]) -> None:
        self.docs = docs
        self.extend(docs)

    def extend(self, new_docs: List[Document]) -> None:
        """Indexes `new_docs`, which must be the documents at positions len(self.doc_len).. of `self.docs`."""
        doc_id = len(self.doc_len)
        for doc in new_docs:
            tokens = tokenize(doc.page_content)
            self.doc_len.append(len(tokens))
            for term, tf in Counter(tokens).items():
                tid = self.vocab.get(term)
                if tid is None:
                    tid = len(self.vocab)
                    self.vocab[term] = tid
                    self.post_docs.append(array("I"))
                    self.post_tf.append(array("H"))
                self.post_docs[tid].append(doc_id)
                self.post_tf[tid].append(min(tf, 65535))
            doc_id += 1
        self.avgdl = (sum(self.doc_len) / len(self.doc_len)) if self.doc_len else 1.0

    # ----- disk cache: the postings as a few flat arrays, so loading is a read plus one slice per term -----

    def save_cache(self, path: Path) -> None:
        flat_docs, flat_tf, offsets = array("I"), array("H"), array("Q", [0])
        for pd, pt in zip(self.post_docs, self.post_tf):
            flat_docs.extend(pd)
            flat_tf.extend(pt)
            offsets.append(len(flat_docs))
        state = {"v": CACHE_VERSION, "k1": self.k1, "b": self.b, "vocab": self.vocab, "doc_len": self.doc_len,
                 "flat_docs": flat_docs, "flat_tf": flat_tf, "offsets": offsets}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            pickle.dump(state, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)          # a half-written cache is never picked up
        for old in path.parent.glob("bm25_*.pkl"):
            if old != path:
                old.unlink(missing_ok=True)

    @classmethod
    def load_cache(cls, path: Path) -> Optional["SparseBM25"]:
        try:
            with open(path, "rb") as f:
                s = pickle.load(f)
            if s.get("v") != CACHE_VERSION:
                return None
            idx = cls(k1=s["k1"], b=s["b"])
            idx.vocab, idx.doc_len = s["vocab"], s["doc_len"]
            fd, ft, off = s["flat_docs"], s["flat_tf"], s["offsets"]
            idx.post_docs = [fd[off[i]:off[i + 1]] for i in range(len(off) - 1)]
            idx.post_tf = [ft[off[i]:off[i + 1]] for i in range(len(off) - 1)]
            idx.avgdl = (sum(idx.doc_len) / len(idx.doc_len)) if idx.doc_len else 1.0
            return idx
        except FileNotFoundError:
            return None
        except Exception as e:            # corrupt or incompatible cache: rebuild instead of failing startup
            logger.warning(f"[BM25] Ignoring unreadable cache {path.name}: {e}")
            return None

    def search(self, query: str, k: int = 40, predicate=None) -> List[Tuple[int, float]]:
        """Returns (doc_index, score) for the top-k documents; `predicate(metadata)` filters candidates."""
        n = len(self.doc_len)
        scores: Dict[int, float] = {}
        for term in set(tokenize(query)):
            tid = self.vocab.get(term)
            if tid is None:
                continue
            postings = self.post_docs[tid]
            df = len(postings)
            if df > MAX_DF_SHARE * n:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for doc_id, tf in zip(postings, self.post_tf[tid]):
                dl = self.doc_len[doc_id]
                norm = tf + self.k1 * (1 - self.b + self.b * dl / self.avgdl)
                scores[doc_id] = scores.get(doc_id, 0.0) + idf * tf * (self.k1 + 1) / norm
        if predicate is None:
            return heapq.nlargest(k, scores.items(), key=lambda kv: kv[1])
        out: List[Tuple[int, float]] = []
        for doc_id, score in sorted(scores.items(), key=lambda kv: kv[1], reverse=True):
            if predicate(self.docs[doc_id].metadata):
                out.append((doc_id, score))
                if len(out) >= k:
                    break
        return out


_lock = threading.Lock()
_index: Optional[SparseBM25] = None


def get_bm25_index(vectorstore=None) -> SparseBM25:
    """Process-wide BM25 index over the corpus store's chunks, built on first use.

    `vectorstore` is accepted for older callers; the documents come from the corpus store.
    """
    global _index
    with _lock:
        if _index is None:
            from app.rag.corpus_store import get_corpus_store
            store = get_corpus_store()
            docs = store.docs
            n_base = getattr(store, "n_jsonl", len(docs))      # the chunks.jsonl part; uploads come after it
            cache = _cache_path(store, n_base)
            t0 = time.time()
            index = SparseBM25.load_cache(cache) if cache else None
            if index is not None and len(index.doc_len) == n_base:
                index.docs = docs
                index.extend(docs[n_base:])                    # documents uploaded since the cache was written
                logger.info(f"[BM25] Loaded cached index ({n_base} chunks) in {time.time() - t0:.0f}s.")
            else:
                index = SparseBM25()
                index.docs = docs
                index.extend(docs[:n_base])
                if cache:
                    try:
                        index.save_cache(cache)
                    except Exception as e:
                        logger.warning(f"[BM25] Could not write cache: {e}")
                index.extend(docs[n_base:])
                logger.info(f"[BM25] Built index in {time.time() - t0:.0f}s.")
            _index = index
            logger.info(f"[BM25] Indexed {len(docs)} chunks, {len(index.vocab)} terms.")
        return _index


def _cache_path(store, n_base: int) -> Optional[Path]:
    """data/cache/bm25_<key>.pkl. The key covers the chunk file's identity and the tokenizer, so editing either
    gives a new key and the old cache is simply not found (and is deleted when the new one is written)."""
    source = getattr(store, "source_sig", None)
    if not source:
        return None
    from app.core.config import settings
    key = hashlib.sha1(repr((source, n_base, TOKEN_RE.pattern, sorted(STOPWORDS), MAX_DF_SHARE, CACHE_VERSION))
                       .encode()).hexdigest()[:16]
    return settings.corpus_path / "cache" / f"bm25_{key}.pkl"


def reset_bm25_index() -> None:
    """Drops the cached index so the next query rebuilds it, e.g. after new documents are ingested."""
    global _index
    with _lock:
        _index = None
