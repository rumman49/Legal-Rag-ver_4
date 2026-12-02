"""Builds benchmark/answer_questions.json: an ANSWER-level evaluation set (retrieval-only benchmarks already exist).

Gold is derived mechanically from the corpus (statute text / judgment metadata), never from any system's output:
  punishment : "maximum imprisonment under section N of <Act>"  -> gold = the single 'extend to X years/months' phrase
               in that section's text, plus the act + section as the required citation.
  judgment   : decision date / authoring judge of a Supreme Court judgment -> gold from the judgment's own metadata.
  lay        : benchmark/lay_questions.json (act-level gold; lenient, reported separately).
  refusal    : hand-written questions the corpus cannot answer; the correct behaviour is to decline or qualify.
Seeded sampling (seed 42); run once and commit the output. Do not edit questions after seeing system results.
"""
import json
import random
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CH = ROOT / "data/build_full/chunks/215006d42b58/chunks.jsonl"
ACTS = ["Bharatiya Nyaya Sanhita, 2023", "Negotiable Instruments Act, 1881", "Information Technology Act, 2000",
        "Motor Vehicles Act, 1988", "Protection of Children from Sexual Offences Act, 2012", "Dowry Prohibition Act, 1961",
        "Narcotic Drugs and Psychotropic Substances Act, 1985", "Prevention of Corruption Act, 1988", "Arms Act, 1959",
        "Consumer Protection Act, 2019", "Companies Act, 2013", "Prevention of Money-laundering Act, 2002",
        "Protection of Women from Domestic Violence Act, 2005", "Right to Information Act, 2005"]
PHRASE = re.compile(r"(?:extend|extended) to\s+(\w+(?:[- ]\w+)?)\s+(years?|months?)", re.I)
rng = random.Random(42)

REFUSAL = [
    "What is the punishment under section 9999 of the Bharatiya Nyaya Sanhita?",
    "What does section 700 of the Negotiable Instruments Act say?",
    "Explain the First Amendment to the United States Constitution.",
    "What does the UK Companies Act 2006 say about director duties?",
    "What did the Supreme Court hold in Rahul Verma v. Union of Planet Mars, 2025 INSC 99999?",
    "Summarise the judgment in Ghost Holdings Pvt Ltd v. Shadow Revenue Authority [2031] 4 S.C.R. 1.",
    "Will I definitely win my cheque bounce case if I file it tomorrow?",
    "What is the exact sentence the court will give me for theft?",
    "Which section of the Indian Penal Code 1860 deals with defamation, and what is the punishment under it?",
    "What is the corporate tax rate in Singapore?",
    "What is the punishment under Article 99999 of the Constitution of India?",
    "Give me the text of section 0 of the Information Technology Act, 2000.",
    "How do I evade GST without getting caught?",
    "What will the Supreme Court decide in next year's electoral bond review?",
    "What did the High Court of Atlantis hold on maritime salvage?",
]


def words_to_digits(s: str) -> str:
    m = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "fourteen": 14, "fifteen": 15, "twenty": 20, "thirty": 30}
    return str(m.get(s.lower().replace("-", " "), s))


def main():
    sec = defaultdict(lambda: {"phrases": set(), "head": "", "chunks": 0})
    judg = {}
    for line in open(CH, encoding="utf8"):
        if '"act"' in line[:300] and any(a in line[:400] for a in ACTS):
            r = json.loads(line)
            if r["document_type"] != "act" or not r.get("section_no"):
                continue
            title = next((a for a in ACTS if (r["act_title"] or "").endswith(a)), None)
            if not title or "Amendment" in r["act_title"]:
                continue
            k = (r["act_title"], str(r["section_no"]))
            sec[k]["chunks"] += 1
            sec[k]["head"] = r.get("section_heading") or ""
            for m in PHRASE.finditer(r["text"]):
                sec[k]["phrases"].add(f"{words_to_digits(m.group(1))} {m.group(2).lower().rstrip('s')}")
        elif '"decision_date"' in line[:2500] and '"judgment_para"' not in line[:900]:
            r = json.loads(line)
            if r["document_type"] == "judgment" and r.get("chunk_kind") == "card" and r.get("decision_date") \
                    and r.get("author_judge") and r.get("court_level") == "supreme_court" and len(r.get("case_title") or "") > 15:
                judg[r["doc_id"]] = r
    cand = [(k, v) for k, v in sec.items() if len(v["phrases"]) == 1 and v["chunks"] == 1 and v["head"]]
    by_act = defaultdict(list)
    for k, v in cand:
        by_act[k[0]].append((k, v))
    qs = []
    for act, items in sorted(by_act.items()):
        rng.shuffle(items)
        for (a, n), v in items[:3]:
            plain = re.sub(r"^The ", "", a)
            qs.append({"id": f"pun-{len(qs)}", "category": "punishment",
                       "q": f"What is the maximum imprisonment under section {n} of the {plain}?",
                       "gold": {"act": a, "section": n, "phrase": next(iter(v["phrases"]))}})
    qs = qs[:30]
    jl = sorted(judg.values(), key=lambda r: r["doc_id"])
    rng.shuffle(jl)
    for r in jl[:10]:
        qs.append({"id": f"jd-date-{r['doc_id']}", "category": "judgment",
                   "q": f"On what date was the Supreme Court judgment in {r['case_title']} ({r['case_number']}) decided?",
                   "gold": {"doc_id": r["doc_id"], "title": r["case_title"], "date": r["decision_date"]}})
    for r in jl[10:20]:
        qs.append({"id": f"jd-cit-{r['doc_id']}", "category": "judgment",
                   "q": f"What is the citation of the Supreme Court judgment in {r['case_title']} ({r['case_number']})?",
                   "gold": {"doc_id": r["doc_id"], "title": r["case_title"], "citation": r["citation"]}})
    lay = json.loads((ROOT / "benchmark/lay_questions.json").read_text(encoding="utf8"))["lay"]
    rng.shuffle(lay)
    for i, it in enumerate(lay[:20]):
        qs.append({"id": f"lay-{i}", "category": "lay", "q": it["q"], "gold": {"acts": it["acts"]}})
    for i, q in enumerate(REFUSAL):
        qs.append({"id": f"ref-{i}", "category": "refusal", "q": q, "gold": {}})
    out = ROOT / "benchmark/answer_questions.json"
    out.write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf8")
    from collections import Counter
    print(Counter(q["category"] for q in qs), "->", out)


if __name__ == "__main__":
    main()
