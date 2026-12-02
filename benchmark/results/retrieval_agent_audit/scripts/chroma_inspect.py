"""READ-ONLY inspection of the live Chroma sqlite (mode=ro). Never opens a Chroma client, never writes."""
import sqlite3, sys, json, pickle, collections
SCR = sys.argv[1]
c = sqlite3.connect("file:C:/Projects/Legal-Rag-ver_4/data/build_full/indexes/full/chroma/chroma.sqlite3?mode=ro", uri=True)
c.execute("pragma query_only=1")
cols = dict(c.execute("select id,name from collections"))
seg = {}
for sid, coll in c.execute("select id,collection from segments where scope='METADATA'"): seg[sid] = cols[coll]
ids = collections.defaultdict(set); rowid = {}
for sid, name in seg.items():
    for rid, eid in c.execute("select id, embedding_id from embeddings where segment_id=?", (sid,)):
        ids[name].add(eid); rowid.setdefault(name, {})[rid] = eid
pickle.dump({k: v for k, v in ids.items()}, open(SCR + "/chroma_ids.pkl", "wb"))
out = {"counts": {k: len(v) for k, v in ids.items()}}
split = [k for k in ids if k != "chunks"]
allsplit = collections.Counter()
for k in split:
    for i in ids[k]: allsplit[i] += 1
out["split_union"] = len(allsplit); out["ids_in_more_than_one_split"] = sum(1 for v in allsplit.values() if v > 1)
out["in_chunks_not_in_split"] = len(ids["chunks"] - set(allsplit)); out["in_split_not_in_chunks"] = len(set(allsplit) - ids["chunks"])
# metadata key coverage per collection (string/int/float/bool value tables share embedding_metadata)
for name in cols.values():
    sid = [s for s, n in seg.items() if n == name][0]
    cov = {}
    for k, n in c.execute("select em.key, count(*) from embedding_metadata em join embeddings e on e.id=em.id where e.segment_id=? group by em.key", (sid,)):
        cov[k] = n
    out.setdefault("metadata_key_counts", {})[name] = cov
    dts = {}
    for v, n in c.execute("select em.string_value, count(*) from embedding_metadata em join embeddings e on e.id=em.id where e.segment_id=? and em.key='document_type' group by 1", (sid,)):
        dts[v] = n
    out.setdefault("document_type", {})[name] = dts
json.dump(out, open("chroma_inspect.json", "w", encoding="utf8"), indent=1)
print("done")
