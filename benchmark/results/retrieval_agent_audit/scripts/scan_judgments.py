"""READ-ONLY: judgment-chunk quality: layout noise, role distribution per document, role/content sanity checks."""
import json, re, collections, random
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
random.seed(5)
NOISE = re.compile(r"(?:\b[A-H]\s){4,}")          # SCR margin letters "A B C D E F G H"
per_doc = collections.defaultdict(collections.Counter)
noise = collections.Counter(); tot = 0
role_cues = collections.Counter()
samples = collections.defaultdict(list)
HELD = re.compile(r"\b(we hold|it is held|held that|we are of the (?:considered )?opinion|we direct|appeal is (?:allowed|dismissed))\b", re.I)
SUBM = re.compile(r"\b(learned (?:senior )?counsel|submitted that|contended that|argued that)\b", re.I)
for line in open(P, encoding="utf8"):
    r = json.loads(line)
    if r.get("document_type") != "judgment" or r.get("chunk_kind") == "card":
        continue
    tot += 1
    role = r.get("judgment_role") or "none"
    per_doc[r["doc_id"]][role] += 1
    t = r["text"]
    if NOISE.search(t):
        noise["chunks_with_margin_letters"] += 1
    if role == "submissions" and HELD.search(t): role_cues["submissions_chunk_with_holding_language"] += 1
    if role == "conclusion" and SUBM.search(t): role_cues["conclusion_chunk_with_counsel_language"] += 1
    if role == "facts" and HELD.search(t): role_cues["facts_chunk_with_holding_language"] += 1
    if role == "analysis" and SUBM.search(t): role_cues["analysis_chunk_with_counsel_language"] += 1
    if role in ("conclusion", "submissions") and len(samples[role]) < 400 and random.random() < 0.002:
        samples[role].append({"doc": r["doc_id"], "title": r["act_title"][:60], "para": r.get("para_range"), "head": t[:260]})
    role_cues[f"n_{role}"] += 1
big = [(d, c) for d, c in per_doc.items() if sum(c.values()) >= 40 and c["conclusion"] / sum(c.values()) > 0.4]
out = dict(judgment_body_chunks=tot, **noise, role_cues=dict(role_cues), docs=len(per_doc),
           docs_with_conclusion_over_40pct=len(big), docs_ge40_chunks=sum(1 for c in per_doc.values() if sum(c.values()) >= 40),
           docs_with_no_conclusion=sum(1 for c in per_doc.values() if c["conclusion"] == 0),
           docs_with_no_analysis=sum(1 for c in per_doc.values() if c["analysis"] == 0),
           samples_conclusion=random.sample(samples["conclusion"], min(16, len(samples["conclusion"]))),
           samples_submissions=random.sample(samples["submissions"], min(10, len(samples["submissions"]))))
json.dump(out, open("scan_judgments.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
print({k: v for k, v in out.items() if not k.startswith("samples")})
