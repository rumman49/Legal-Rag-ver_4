"""Offline corpus builder: clean -> classify -> extract metadata -> segment -> chunk -> chunks.jsonl.

Produces the chunks.jsonl / manifest.json layout that rag/corpus_store.py reads, with extra metadata
fields (jurisdiction, status, parent act, court, judges, citations, ...) used for filtering.
Run it with `python build_corpus.py --help` from the repo root.
"""
