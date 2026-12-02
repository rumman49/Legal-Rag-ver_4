"""Scores retrieval_http_raw.json against the MANUAL gold in retrieval_questions.json. usage: evaluate_retrieval.py <catalog.json>
Binary relevance for hit/precision/MRR = rel>=1; nDCG uses graded rel (2/1). Unlabelled retrieved items count as NOT relevant
(precision is therefore a lower bound; unlabelled items are listed for manual adjudication)."""
import json, math, sys, collections
cat = json.load(open(sys.argv[1], encoding="utf8"))["docs"]
src2doc = {e["src"]: d for d, e in cat.items()}
Qf = json.load(open("retrieval_questions.json", encoding="utf8")); DOCS = Qf["docs"]; Q = Qf["questions"]
raw = json.load(open("retrieval_http_raw.json", encoding="utf8"))
K = 4


def gold_key(g):
    if g["doc"].startswith("j:"):
        return (g["doc"][2:], None)
    return (DOCS[g["doc"]], g.get("sec") or g.get("art"))


rows, per_q = [], []
for q in Q:
    r = raw.get(q["id"])
    if not r or not r.get("response"):
        continue
    resp = r["response"]; cites = resp.get("citations") or []
    got = []
    for c in cites:
        d = src2doc.get(c.get("document_name"))
        sec = c.get("section_no") or c.get("article_no") or c.get("rule_no") or None
        is_j = (c.get("document_type") == "judgment")
        got.append({"doc": d, "sec": None if is_j else (str(sec) if sec else None), "title": (c.get("case_title") or c.get("act_name") or "")[:60],
                    "type": c.get("document_type"), "status": c.get("status"), "part": c.get("judgment_part"), "text": c.get("text") or ""})
    rec = {"id": q["id"], "cat": q["cat"], "q": q["q"], "latency_s": r["latency_s"], "returned": len(got), "documents_count": resp.get("documents_count"),
           "provider": resp.get("provider"), "retrieved": [{k: v for k, v in g.items() if k != "text"} for g in got]}
    if q.get("expect_decline"):
        rec["declined"] = (resp.get("documents_count") == 0)
        per_q.append(rec); continue
    gold = {gold_key(g): g["rel"] for g in q["gold"]}
    rel_of = []; credited = set(); gains = []
    for g in got:
        k = (g["doc"], g["sec"])
        if k not in gold and g["doc"] and (g["doc"], None) in gold: k = (g["doc"], None)   # judgment gold is doc-level
        rel = gold.get(k, 0)
        if k in credited: rel_for_gain = 0     # a gold item earns gain once (more chunks of the same case do not add)
        else: rel_for_gain = rel
        if rel: credited.add(k)
        rel_of.append(rel)
        gains.append(rel_for_gain)
    top = rel_of[:K]
    gold2 = [k for k, v in gold.items() if v == 2]
    found2 = {k for k in gold2 if any((g["doc"], g["sec"]) == k or (k[1] is None and g["doc"] == k[0]) for g in got[:K])}
    rec.update({"rels_top4": top, "hit@4": any(x >= 1 for x in top), "recall@4_rel2": (len(found2) / len(gold2)) if gold2 else None,
                "precision@4_lowerbound": sum(1 for x in top if x >= 1) / max(1, len(top)),
                "mrr": next((1 / (i + 1) for i, x in enumerate(top) if x >= 1), 0.0)})
    dcg = sum((2 ** x - 1) / math.log2(i + 2) for i, x in enumerate(gains[:K]))
    ideal = sorted(gold.values(), reverse=True)[:K]
    idcg = sum((2 ** x - 1) / math.log2(i + 2) for i, x in enumerate(ideal))
    rec["ndcg@4"] = dcg / idcg if idcg else 0.0
    gdocs = {k[0] for k in gold}
    rec["correct_act_or_case"] = any(g["doc"] in gdocs for g in got[:K])
    rec["correct_section"] = any(((g["doc"], g["sec"]) in gold and gold[(g["doc"], g["sec"])] == 2) for g in got[:K]) if any(k[1] for k in gold) else None
    rec["correct_judgment"] = any((g["doc"], None) in gold for g in got[:K]) if any(k[1] is None for k in gold) else None
    # duplicate slots: items from a doc+section already seen
    seen = set(); dup = 0
    for g in got:
        key = (g["doc"], g["sec"], g["part"]);
        if (g["doc"], g["sec"]) in seen and g["sec"] is not None: dup += 1
        seen.add((g["doc"], g["sec"]))
    rec["duplicate_provision_slots"] = dup
    rec["unlabelled_in_top4"] = [f"{g['title']} | {g['sec'] or g['part']}" for g, x in zip(got[:K], top) if x == 0]
    if q.get("must_contain"):
        gt = [g for g, x in zip(got, rel_of) if x == 2]
        full = " ".join(g["text"] for g in gt).lower(); trunc = " ".join(g["text"][:1800] for g in gt).lower()
        rec["must_contain_in_retrieved_full_text"] = {s: s.lower() in full for s in q["must_contain"]}
        rec["must_contain_within_first_1800_chars(LLM view)"] = {s: s.lower() in trunc for s in q["must_contain"]}
    if q.get("needs"):
        need = set(q["needs"]); have = set()
        for g, x in zip(got[:K + 4], rel_of[:K + 4]):
            if x >= 1: have.add("judgment" if g["type"] == "judgment" else "statute")
        rec["has_both_statute_and_judgment"] = need <= have
    per_q.append(rec)

scored = [p for p in per_q if "hit@4" in p]
agg = lambda ps, k: round(sum(p[k] for p in ps if p.get(k) is not None) / max(1, len([p for p in ps if p.get(k) is not None])), 3)
by_cat = {}
for c in sorted({p["cat"] for p in scored}):
    ps = [p for p in scored if p["cat"] == c]
    by_cat[c] = {"n": len(ps), "hit@4": agg(ps, "hit@4"), "recall@4_rel2": agg(ps, "recall@4_rel2"), "precision@4_lb": agg(ps, "precision@4_lowerbound"), "mrr": agg(ps, "mrr"), "ndcg@4": agg(ps, "ndcg@4"),
                 "correct_act_or_case": agg(ps, "correct_act_or_case")}
dec = [p for p in per_q if "declined" in p]
summary = {"n_scored": len(scored), "overall": {k: agg(scored, k) for k in ("hit@4", "recall@4_rel2", "precision@4_lowerbound", "mrr", "ndcg@4", "correct_act_or_case")},
           "correct_section_rate": agg([p for p in scored if p.get("correct_section") is not None], "correct_section"),
           "correct_judgment_rate": agg([p for p in scored if p.get("correct_judgment") is not None], "correct_judgment"),
           "by_category": by_cat, "decline_questions": {"n": len(dec), "correctly_declined": sum(1 for p in dec if p["declined"])},
           "mean_latency_s": round(sum(p["latency_s"] for p in per_q) / max(1, len(per_q)), 1)}
json.dump({"summary": summary, "per_question": per_q}, open("retrieval_eval.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
print(json.dumps(summary, indent=1))
for p in per_q:
    if "hit@4" in p:
        print(p["id"], p["cat"], "hit", int(p["hit@4"]), "rels", p["rels_top4"], "ret", p["returned"], "|", [f"{t['title'][:28]}|{t['sec'] or t['part']}" for t in p["retrieved"]][:6])
    else:
        print(p["id"], p["cat"], "DECLINED" if p["declined"] else "ANSWERED", [f"{t['title'][:28]}|{t['sec'] or t['part']}" for t in p["retrieved"]][:4])
