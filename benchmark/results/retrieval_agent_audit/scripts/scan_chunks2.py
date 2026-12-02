"""READ-ONLY second pass over the live chunk file: full key coverage, group-key collisions, overlap, boundary, judgments.
Writes scan_chunks2.json (+ samples). Big id->collection map goes to the path in argv[1] (scratchpad), not the report dir."""
import json, sys, collections, random, re
sys.path.insert(0, r"C:/Projects/Legal-Rag-ver_4/backend")
from app.rag.collections import classify
from app.rag.corpus_store import _normalize, _group_key
import hashlib
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
SCR = sys.argv[1]
random.seed(11)
keys = collections.defaultdict(collections.Counter); tot = collections.Counter()
grp = {}            # group-key hash -> [n_chunks, chars, first_doc_id, multi_doc(bool), type]
court = collections.Counter(); year = collections.Counter(); level = collections.Counter(); jrole = collections.Counter()
outcome = collections.Counter()
overlap = collections.Counter(); prev = None
res = collections.defaultdict(list); seen = collections.Counter()
def keep(tag, r, k=5):
    seen[tag] += 1
    if len(res[tag]) < k: res[tag].append(r)
    else:
        j = random.randint(0, seen[tag]-1)
        if j < k: res[tag][j] = r
sigs = {}; dups = []
out = open(SCR + "/id_coll.tsv", "w", encoding="utf8")
n = 0
for line in open(P, encoding="utf8"):
    r = json.loads(line); n += 1
    dt = r.get("document_type"); txt = r.get("text") or ""; kind = r.get("chunk_kind")
    tot[dt] += 1
    for k, v in r.items():
        if v not in (None, "", []): keys[dt][k] += 1
    coll, why = classify(r)
    sig = (r.get("act_title"), r.get("provision_path"), hashlib.sha1(txt.encode("utf8")).hexdigest())
    skipped = sig in sigs
    if skipped: dups.append({"chunk_id": r["chunk_id"], "dup_of": sigs[sig], "type": dt, "path": r.get("provision_path"), "title": r.get("act_title"), "doc_id": r.get("doc_id"), "chars": len(txt)})
    else: sigs[sig] = r["chunk_id"]
    out.write(f"{r['chunk_id']}\t{coll}\t{int(skipped)}\t{dt}\t{r.get('doc_id')}\n")
    m = _normalize(r)
    gk = hashlib.md5(repr(_group_key(m)).encode("utf8")).hexdigest()[:16]
    g = grp.get(gk)
    if g is None: grp[gk] = [1, len(txt), r.get("doc_id"), False, dt]
    else:
        g[0] += 1; g[1] += len(txt)
        if g[2] != r.get("doc_id"): g[3] = True
    if dt == "judgment":
        court[r.get("court")] += 1; year[r.get("decision_year")] += 1; level[r.get("court_level")] += 1
        jrole[(kind, r.get("judgment_role"))] += 1
        if kind == "card": outcome[r.get("outcome")] += 1
    # sequential-part analysis (chunks are written in document order)
    if prev and r.get("provision_path") == prev.get("provision_path") and r.get("doc_id") == prev.get("doc_id") and (r.get("part_index") or 0) == (prev.get("part_index") or 0) + 1:
        pt = prev["text"]; head = txt[:50]
        overlap["consecutive_parts"] += 1
        if head and head in pt[-400:]: overlap["overlap_present"] += 1
        endc = pt.rstrip()[-1:]
        if endc not in ".;:)\"'”’": overlap["prev_part_ends_mid_sentence"] += 1; keep(f"midsentence|{dt}", {"prev_tail": pt[-200:], "next_head": txt[:200], "path": r.get("provision_path"), "title": r.get("act_title")}, 4)
        b = txt.strip()
        if re.match(r"(Provided|Explanation|Exception|Illustration)", b): overlap["part_starts_with_proviso_or_expl"] += 1; keep(f"proviso_split|{dt}", r, 3)
    prev = r
    if kind != "card":
        if len(txt) < 120: keep(f"tiny|{dt}", r, 4)
        if (r.get("part_count") or 1) > 1: keep(f"multipart|{dt}", r, 3)
        else: keep(f"single|{dt}", r, 3)
    else: keep(f"card|{dt}", r, 2)
out.close()
gstats = collections.defaultdict(lambda: collections.Counter())
for gk, (c, ch, did, multi, dt) in grp.items():
    s = gstats[dt]; s["groups"] += 1; s["chunks"] += c
    if multi: s["groups_spanning_multiple_doc_ids"] += 1; s["chunks_in_multi_doc_groups"] += c
    if ch > 6000: s["groups_over_6000_chars"] += 1; s["chars_dropped_by_merge_cap_total"] += ch - 6000
    if c > 1: s["groups_multichunk"] += 1
    if ch > 1800: s["groups_over_1800_chars"] += 1
res_json = {k: v for k, v in res.items()}
json.dump(res_json, open("scan_samples.json", "w", encoding="utf8"), indent=1, ensure_ascii=False)
json.dump(dups, open("sig_dups.json", "w", encoding="utf8"), indent=1, ensure_ascii=False)
json.dump(dict(total=n, key_coverage={dt: {k: round(c / tot[dt], 4) for k, c in sorted(v.items())} for dt, v in keys.items()},
               groups={dt: dict(v) for dt, v in gstats.items()}, overlap=dict(overlap), court=court.most_common(15), court_level=level, year=sorted(year.items(), key=lambda x: str(x[0])),
               judgment_role=[(str(k), v) for k, v in jrole.most_common()], card_outcome=outcome.most_common(12), dup_count=len(dups)),
          open("scan_chunks2.json", "w", encoding="utf8"), indent=1, ensure_ascii=False, default=lambda o: dict(o))
print("done", n)
