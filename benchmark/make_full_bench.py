"""Builds benchmark/full_questions.json with gold answers sampled from the full build's chunks.jsonl.
Types: prov_exact (section + act), prov_nl (natural language from a section heading, gold act+section),
case_name (A v. B), case_para (paraphrase from the headnote, gold doc_id), none (off-topic)."""
import json, random, re, collections
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
f = ROOT / "data/build_full/chunks/215006d42b58/chunks.jsonl"
random.seed(7)
MAJOR = ["Bharatiya Nyaya Sanhita", "Code of Civil Procedure", "Code of Criminal Procedure", "Companies Act, 2013",
         "Negotiable Instruments Act", "Indian Contract Act", "Information Technology Act", "Consumer Protection Act, 2019",
         "Hindu Marriage Act", "Hindu Succession Act", "Motor Vehicles Act", "Insolvency and Bankruptcy Code",
         "Right to Information Act", "Arbitration and Conciliation Act", "Limitation Act", "Transfer of Property Act",
         "Specific Relief Act", "Bharatiya Sakshya", "Protection of Children from Sexual Offences", "Narcotic Drugs"]
secs = collections.defaultdict(dict); cases = {}; heads = collections.defaultdict(list)
for l in open(f, encoding="utf-8"):
    r = json.loads(l)
    t = r.get("document_type")
    if t == "act" and r.get("section_no") and r.get("section_heading"):
        a = r["act_title"]
        for m in MAJOR:
            if m.lower() in a.lower():
                secs[a].setdefault(str(r["section_no"]), r["section_heading"].strip())
    elif t == "judgment":
        d = r["doc_id"]
        if r.get("judgment_role") == "headnote" and d not in heads:
            heads[d].append(r["text"])
        if r.get("court_level") == "supreme_court" and d not in cases and r.get("petitioner") and r.get("respondent"):
            cases[d] = (r["act_title"], r["petitioner"], r["respondent"], r.get("decision_year"))
out = {"prov_exact": [], "prov_nl": [], "case_name": [], "case_para": [], "none": []}
good = [(a, s, h) for a, d in secs.items() for s, h in d.items()
        if 22 < len(h) < 90 and not re.search(r"omitted|repealed|substituted|inserted|section \d|\[|\(", h, re.I) and re.fullmatch(r"\d{1,3}[A-Z]?", s)]
random.shuffle(good)
for a, s, h in good[:60]:
    out["prov_exact"].append({"q": f"What does section {s} of the {re.sub(r'[.,]$','',a)} say?", "act": a, "sec": s})
for a, s, h in good[60:120]:
    out["prov_nl"].append({"q": f"{re.sub(r'[.,]$','',h)} under the {re.sub(r'[.,]$','',a)}", "act": a, "sec": s})
ids = [d for d in cases if d in heads]; random.shuffle(ids)
for d in ids[:50]:
    t, p, r, y = cases[d]
    out["case_name"].append({"q": f"Summarise {t.rstrip('.')}", "doc_id": d, "title": t})
for d in ids[50:100]:
    h = re.sub(r"\s+", " ", heads[d][0])
    h = re.sub(r"^\[[^\]]*\]\s*[^\n]{0,200}?(?:v\.|vs\.?)[^\n]{0,200}?\n?", "", h)
    sent = [x for x in re.split(r"(?<=[.;:])\s", h) if 80 < len(x) < 300 and x[0].isupper() and len(re.findall(r"[A-Za-z]{3,}", x)) >= 12
            and not re.search(r"Reports|From the Judgment|Digital|�|CIVIL APPEAL|SLP|No\.\s*\d", x)]
    if sent:
        out["case_para"].append({"q": "Which Supreme Court judgment held: " + sent[0][:240], "doc_id": d, "title": cases[d][0]})
out["none"] = ["What is the capital of France?", "How do I bake a chocolate cake?", "Who won the 2011 cricket world cup?",
  "Explain quantum entanglement", "What is the price of bitcoin today?", "section 9999 of the Bharatiya Nyaya Sanhita",
  "Write me a poem about the sea", "Best restaurants in Mumbai", "How to learn python programming", "weather in Delhi tomorrow"]
(ROOT / "benchmark/full_questions.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
print({k: len(v) for k, v in out.items()})
