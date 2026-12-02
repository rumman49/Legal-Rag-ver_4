"""READ-ONLY: pulls real indexed chunks used as good/bad examples in chunking_audit.md, plus group-key collision examples."""
import json, sys, collections
sys.path.insert(0, r"C:/Projects/Legal-Rag-ver_4/backend")
from app.rag.corpus_store import _normalize, _group_key
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
WANT = {("96806875faa6", "101"): "BNS s101", ("96806875faa6", "103"): "BNS s103", ("ba721079fbaa", "138"): "NI s138",
        ("5a47d6c8cf39", "8"): "RTI s8", ("44024528a251", "420"): "IPC s420", ("1f5a696ede73", "69"): "CPA s69"}
JDOC = "71c7fb39be91"   # Navtej Singh Johar
ex = collections.defaultdict(list); jd = []; first = {}; coll = collections.defaultdict(list)
for line in open(P, encoding="utf8"):
    r = json.loads(line)
    k = (r["doc_id"], str(r.get("section_no")))
    if k in WANT:
        ex[WANT[k]].append({a: r.get(a) for a in ("chunk_id", "provision_path", "part_index", "part_count", "section_heading", "chunk_kind", "text")})
    if r["doc_id"] == JDOC:
        jd.append({a: r.get(a) for a in ("chunk_id", "chunk_kind", "judgment_role", "para_range", "part_index", "part_count", "provision_path")} | {"chars": len(r["text"]), "head": r["text"][:140]})
    gk = repr(_group_key(_normalize(r)))
    f = first.setdefault(gk, (r["doc_id"], r["act_title"], r["document_type"], r.get("provision_path")))
    if f[0] != r["doc_id"] and len(coll[r["document_type"]]) < 3 and not any(c["group"] == gk for c in coll[r["document_type"]]):
        coll[r["document_type"]].append({"group": gk, "doc_a": f, "doc_b": (r["doc_id"], r["act_title"], r["document_type"], r.get("provision_path")), "text_b": r["text"][:200]})
json.dump({"provisions": ex, "navtej_chunks": jd, "group_collisions": coll}, open("examples.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
print({k: len(v) for k, v in ex.items()}, len(jd), {k: len(v) for k, v in coll.items()})
