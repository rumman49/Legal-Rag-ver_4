"""READ-ONLY full scan of the live chunk file. Writes scan_chunks.json. No index is touched."""
import json, sys, hashlib, collections, random, re, statistics
sys.path.insert(0, r"C:/Projects/Legal-Rag-ver_4/backend")
from app.rag.collections import classify
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
random.seed(7)
n = 0; ids = {}; dup_ids = 0
by_type = collections.defaultdict(lambda: dict(chunks=0, docs=set(), kinds=collections.Counter(), lens=[], fields=collections.Counter(), empty=0, tiny=0, huge=0))
sigs = {}; sig_dups = []
plan_cnt = collections.Counter()
chunk_coll = {}  # chunk_id -> collection (all, incl. dups)  (memory ok)
samples = collections.defaultdict(list)  # reservoir per (type,kind)
seen_s = collections.Counter()
part_bad = 0
mid_cut = collections.Counter(); mid_tot = collections.Counter()
prov = collections.Counter(); prov_tot = collections.Counter()
judg_sections = collections.Counter()
para_marker = collections.Counter()
act_missing_section = collections.Counter()
FIELDS = ["doc_id","source_url","act_title","provision_path","heading_context","section_no","section_heading","citation","court","case_title","decision_date","status","jurisdiction","part_index","part_count","act_year","page","pages","page_no","parent_id","amend","amendment","repealed_by","effective_date","enacted_date","judges","outcome","petitioner","respondent"]
for line in open(P, encoding="utf8"):
    r = json.loads(line); n += 1
    cid = r["chunk_id"]
    if cid in ids: dup_ids += 1
    ids[cid] = 1
    dt = r.get("document_type") or "MISSING"
    t = by_type[dt]; t["chunks"] += 1; t["docs"].add(r.get("doc_id") or r.get("source_file")); t["kinds"][r.get("chunk_kind")] += 1
    txt = r.get("text") or ""
    L = len(txt); t["lens"].append(L)
    if not txt.strip(): t["empty"] += 1
    if L < 200: t["tiny"] += 1
    if L > 4000: t["huge"] += 1
    for f in FIELDS:
        if r.get(f) not in (None, "", []): t["fields"][f] += 1
    sig = (r.get("act_title"), r.get("provision_path"), hashlib.sha1(txt.encode("utf8")).hexdigest())
    coll, why = classify(r)
    if not txt.strip(): coll, why = "legal_other", "empty text"
    chunk_coll[cid] = coll
    if sig in sigs:
        sig_dups.append((cid, sigs[sig], r.get("provision_path"), dt))
    else:
        sigs[sig] = cid; plan_cnt[coll] += 1
    pc, pi = r.get("part_count"), r.get("part_index")
    if pc and pi and pi > pc: part_bad += 1
    k = r.get("chunk_kind")
    key = f"{dt}|{k}"
    seen_s[key] += 1
    if len(samples[key]) < 6: samples[key].append(r)
    else:
        j = random.randint(0, seen_s[key]-1)
        if j < 6: samples[key][j] = r
    # boundary heuristics on body chunks
    if k not in ("card",) and L > 0:
        mid_tot[dt] += 1
        body = txt.strip()
        if body[0].islower() or body[0] in ",;)": mid_cut[dt] += 1
        prov_tot[dt] += 1
        if re.search(r"\bProvided\b", body): prov[dt] += 1
    if dt == "judgment":
        pp = r.get("provision_path") or ""
        parts = pp.split("\u203a")
        if len(parts) > 1: judg_sections[parts[1].strip().split(" ")[0] if parts[1].strip() else "?"] += 1
        if "\u00b6" in pp: para_marker["with_para"] += 1
        else: para_marker["no_para"] += 1
out = dict(total_lines=n, unique_ids=len(ids), dup_ids=dup_ids, sig_dups=len(sig_dups), sig_dup_by_type=collections.Counter(d[3] for d in sig_dups),
           sig_dup_sample=sig_dups[:15], plan_counts=plan_cnt, part_index_gt_count=part_bad,
           mid_cut=mid_cut, body_chunks=mid_tot, provisos=prov, judg_sections=judg_sections.most_common(40), para_marker=para_marker, by_type={})
for dt, t in by_type.items():
    L = sorted(t["lens"]); m = len(L)
    q = lambda p: L[min(m-1, int(p*m))]
    out["by_type"][dt] = dict(chunks=t["chunks"], docs=len(t["docs"]), kinds=t["kinds"], empty=t["empty"], tiny_lt200=t["tiny"], huge_gt4000=t["huge"],
        len_chars=dict(mean=round(sum(L)/m), p5=q(.05), p50=q(.5), p95=q(.95), p99=q(.99), max=L[-1]),
        field_coverage={f: round(c/t["chunks"], 4) for f, c in sorted(t["fields"].items())})
json.dump(out, open("scan_chunks.json", "w"), indent=1, default=lambda o: dict(o) if isinstance(o, collections.Counter) else list(o))
# save chunk -> collection plan and samples
json.dump({k: [{a: b for a, b in s.items()} for s in v] for k, v in samples.items()}, open("scan_samples.json", "w"), indent=1, ensure_ascii=False)
with open("chunk_ids_plan.tsv", "w") as f:
    for c, v in chunk_coll.items(): f.write(f"{c}\t{v}\n")
print("done", n)
