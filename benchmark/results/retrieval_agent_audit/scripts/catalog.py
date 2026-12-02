"""READ-ONLY: per-document catalog of the live chunk file (title, type, jurisdiction, status, section map for headline acts)."""
import json, re, sys, collections
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
KEY = re.compile(r"bharatiya nyaya|bharatiya nagarik|bharatiya sakshya|indian penal code|code of criminal procedure|negotiable instruments|constitution of india|"
                 r"companies act, 2013|indian evidence act|code of civil procedure|protection of children from sexual|information technology act|"
                 r"consumer protection act|hindu marriage act|motor vehicles act|limitation act|indian contract act|transfer of property|specific relief|"
                 r"arbitration and conciliation|insolvency and bankruptcy|right to information|domestic violence|dowry prohibition|narcotic drugs|"
                 r"protection of women from|prevention of corruption|scheduled castes and the scheduled tribes|sexual harassment of women", re.I)
docs = {}; sec = collections.defaultdict(lambda: collections.defaultdict(list))
for line in open(P, encoding="utf8"):
    r = json.loads(line)
    d = r["doc_id"]; t = r.get("act_title") or ""
    e = docs.get(d)
    if e is None:
        e = docs[d] = dict(title=t, type=r.get("document_type"), jur=r.get("jurisdiction"), status=r.get("status"), year=r.get("act_year") or r.get("decision_year"),
                           court=r.get("court"), citation=r.get("citation"), src=r.get("source_file"), n=0, url=r.get("source_url"), case_number=r.get("case_number"))
    e["n"] += 1
    if r.get("document_type") != "judgment" and KEY.search(t) and r.get("section_no"):
        sec[d][str(r["section_no"])].append(r["chunk_id"])
json.dump(dict(docs=docs, sections={d: dict(v) for d, v in sec.items()}), open(sys.argv[1] + "/catalog.json", "w", encoding="utf8"), ensure_ascii=False)
print(len(docs), len(sec))
