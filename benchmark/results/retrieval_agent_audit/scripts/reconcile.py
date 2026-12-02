"""Id-level reconciliation of chunks.jsonl vs the five Chroma collections (inputs are read-only extracts)."""
import pickle, json, sys, collections
SCR = sys.argv[1]
ids = pickle.load(open(SCR + "/chroma_ids.pkl", "rb"))
plan = {}; skipped = set()
for l in open(SCR + "/id_coll.tsv", encoding="utf8"):
    c, coll, sk, dt, did = l.rstrip("\n").split("\t"); plan[c] = (coll, dt)
    if sk == "1": skipped.add(c)
jset = set(plan)
chunks = ids["chunks"]
split = {k: v for k, v in ids.items() if k != "chunks"}
union = set().union(*split.values())
out = {}
out["jsonl_chunks"] = len(jset)
out["chroma_original"] = len(chunks)
out["jsonl_not_in_chroma_original"] = len(jset - chunks)
out["chroma_original_not_in_jsonl"] = len(chunks - jset)
extra = chunks - jset
out["chroma_only_ids_by_split"] = {k: len(extra & v) for k, v in split.items()}
out["chroma_only_ids_in_no_split"] = len(extra - union)
notin = chunks - union
out["original_not_in_any_split"] = len(notin)
out["original_not_in_split_equals_sig_dups"] = (notin == skipped)
out["sig_dups_by_type"] = dict(collections.Counter(plan[c][1] for c in skipped))
out["split_vs_plan_mismatch"] = sum(1 for c in jset - skipped if c in union and c not in split[plan[c][0]])
out["split_ids_not_in_original"] = len(union - chunks)
json.dump(out, open("reconcile.json", "w"), indent=1)
print(json.dumps(out, indent=1))
