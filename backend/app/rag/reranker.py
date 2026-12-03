"""Legal Document Reranker using FlashRank or CrossEncoder."""
from pathlib import Path
from typing import List
from langchain_core.documents import Document
from flashrank import Ranker, RerankRequest
from app.core.config import settings


_shared_reranker = None


def get_shared_reranker():
    """Returns singleton instance of LegalReranker to avoid expensive reload overhead."""
    global _shared_reranker
    if _shared_reranker is None:
        _shared_reranker = LegalReranker()
    return _shared_reranker


class LegalReranker:
    """Reranks retrieved legal context using FlashRank cross-encoder models."""

    def __init__(self, model_name: str = "ms-marco-MiniLM-L-12-v2"):
        cache_dir = Path(settings.LOCAL_CACHE_DIRECTORY).resolve()
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.ranker = Ranker(model_name=model_name, cache_dir=str(cache_dir))

    @staticmethod
    def _passage_text(doc: Document) -> str:
        heading = doc.metadata.get("heading_context")
        return f"{heading}\n{doc.page_content}" if heading else doc.page_content

    def rerank(self, query: str, documents: List[Document], top_k: int = 4) -> List[Document]:
        """Reranks documents based on semantic relevance to the query."""
        if not documents:
            return []

        # The section heading ("Dishonour of cheque for insufficiency ...") is often the strongest
        # relevance signal, and many chunks are provisos or explanations that never restate it.
        passages = [
            {"id": str(idx), "text": self._passage_text(doc), "metadata": doc.metadata}
            for idx, doc in enumerate(documents)
        ]

        rerank_request = RerankRequest(query=query, passages=passages)
        results = self.ranker.rerank(rerank_request)

        reranked_docs: List[Document] = []
        for res in results[:top_k]:
            doc_idx = int(res["id"])
            original_doc = documents[doc_idx]
            original_doc.metadata["rerank_score"] = res.get("score", 0.0)
            reranked_docs.append(original_doc)

        return reranked_docs


# ----- second stage: multilingual cross-encoder plus legal structure priors ------------------------------

import math
import os
import re

LEGAL_MODEL_DIR = Path(__file__).resolve().parents[3] / "data" / "models" / "bge-reranker-v2-m3"
_STOP = set("the of and for with under what does say which that this section act code any are was were from "
            "into upon about their there shall when where whom whose have has had its not but can may how why who".split())
# Judgment parts that state the law and the result carry more than the party header or the arguments.
ROLE_PRIOR = {"headnote": 0.06, "conclusion": 0.06, "analysis": 0.02, "issues": 0.03,
              "facts": 0.0, "submissions": -0.05, "header": -0.12}

def _device() -> str:
    """CUDA when the installed torch can use the GPU (queries embed and rerank several times faster), else CPU."""
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


_legal_ce = None


def _load_legal_ce():
    global _legal_ce
    if _legal_ce is None:
        if os.environ.get("LEGAL_RERANKER", "1") == "0" or not (LEGAL_MODEL_DIR / "model.safetensors").exists():
            _legal_ce = False
        else:
            from sentence_transformers import CrossEncoder
            _legal_ce = CrossEncoder(str(LEGAL_MODEL_DIR), max_length=384, device=_device())
    return _legal_ce


def _terms(text: str) -> set:
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in _STOP}


def legal_rerank(query: str, docs: List[Document], top_k: int = 4, statute_bonus: float = 0.0,
                 central_bonus: float = 0.0) -> List[Document]:
    """Re-scores the first-stage candidates with the multilingual BGE cross-encoder, then adds legal priors:
    overlap between the query and the provision's heading / act title, and a prior by judgment part.
    Sets metadata["legal_score"] in 0..1 (probability-like). Returns docs sorted by it."""
    ce = _load_legal_ce()
    if not ce or not docs:
        return docs[:top_k]
    passages = []
    for d in docs:
        head = d.metadata.get("heading_context") or d.metadata.get("section_title") or ""
        passages.append((query, (head + chr(10) + d.page_content)[:1800]))
    from app.rag.gpu_guard import guarded
    logits = guarded(ce.predict, passages, show_progress_bar=False, batch_size=8)
    q_terms = _terms(query)
    for d, z in zip(docs, logits):
        p = 1.0 / (1.0 + math.exp(-float(z)))
        head_terms = _terms(f"{d.metadata.get('section_title') or ''} {d.metadata.get('act_name') or ''}")
        overlap = len(q_terms & head_terms) / max(1, len(q_terms)) if q_terms else 0.0
        prior = ROLE_PRIOR.get(d.metadata.get("judgment_role") or "", 0.0)
        d.metadata["ce_score"] = round(p, 4)
        d.metadata["legal_score"] = round(min(1.0, max(0.0, p + 0.15 * overlap + prior)), 4)
        # Ranking (not gating) prefers statutes for plain-language questions.
        is_case = d.metadata.get("document_type") == "judgment"
        d.metadata["rank_score"] = (d.metadata["legal_score"] + (0.0 if is_case else statute_bonus)
                                    + (central_bonus if d.metadata.get("jurisdiction") == "Central" else 0.0))
    return sorted(docs, key=lambda d: d.metadata["rank_score"], reverse=True)[:top_k]
