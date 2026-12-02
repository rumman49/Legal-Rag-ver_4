"""Builds data/mappings/verified/statute_mapping.jsonl: every row of the raw correspondence table cross-checked against the
statute texts in the production corpus (read-only). Nothing is written to Chroma or to the raw table.

  .venv\\Scripts\\python.exe scripts/build_statute_mapping.py
"""
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.rag import statute_mapping as sm  # noqa: E402
from app.rag.corpus_store import get_corpus_store  # noqa: E402

NEEDLE = {}
for _p in sm.PAIRS.values():
    NEEDLE[_p["old"]] = _p["old_needle"]
    NEEDLE[_p["new"]] = _p["new_needle"]


def main():
    store = get_corpus_store()
    cache = {}

    def get(act: str, section: str):
        key = (act, section)
        if key in cache:
            return cache[key]
        needle = NEEDLE[act]
        docs = [d for d in store.find_provisions(needle, section_no=section, limit=8)
                if needle in str(d.metadata.get("act_name", "")).lower()
                and not any(w in str(d.metadata.get("act_name", "")).lower() for w in ("amendment", "repeal", "rules", "regulations"))]
        docs.sort(key=lambda d: len(str(d.metadata.get("act_name", ""))))
        res = (str(docs[0].metadata.get("section_title") or ""), docs[0].page_content) if docs else None
        cache[key] = res
        return res

    maps = sm.build(get)
    out = sm.write(maps)
    by = collections.Counter((m.pair, m.relation) for m in maps)
    print(json.dumps({f"{k[0]}:{k[1]}": v for k, v in sorted(by.items())}, indent=1))
    print("total", len(maps), "->", out)
    # a small sample of every tier for the report
    for tier in ("exact", "partial", "uncertain"):
        for m in [x for x in maps if x.relation == tier][:2]:
            print(tier, m.original_act, m.original_sections, "->", m.current_act, m.current_sections, m.verification, m.change["legal_position"])


if __name__ == "__main__":
    main()
