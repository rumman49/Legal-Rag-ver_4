"""READ-ONLY: what act-type chunks without a section_no are, whether tables/schedules/amendment notes survive as text."""
import json, re, collections
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
no_sec = collections.Counter(); ex = {}
table = collections.Counter(); amend = collections.Counter(); tot = collections.Counter(); sched_ex = []
for line in open(P, encoding="utf8"):
    r = json.loads(line); dt = r["document_type"]; t = r["text"]; tot[dt] += 1
    if dt == "act" and r["chunk_kind"] != "card" and not r.get("section_no"):
        tail = (r["provision_path"].split("\u203a")[-1] or "").strip()
        k = "schedule" if re.match(r"(?i)(the )?(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\w+) schedule|sch\.", tail) else \
            "preamble/objects" if re.search(r"(?i)preamble|objects|statement", tail) else \
            "chapter/part heading" if re.match(r"(?i)(chapter|part)\b", tail) else "other"
        no_sec[k] += 1
        if k not in ex: ex[k] = r["provision_path"][-110:]
    if re.search(r"^\s*\|.*\|\s*$", t, re.M) or t.count(" | ") >= 3: table[dt] += 1;
    if dt in ("act", "schedule") and len(sched_ex) < 2 and (re.search(r"^\s*\|.*\|", t, re.M)): sched_ex.append(t[:400])
    if re.search(r"Amendment notes?:|Subs\. by|Ins\. by|Omitted by", t): amend[dt] += 1
json.dump({"act_chunks_without_section_no": dict(no_sec), "examples": ex, "chunks_with_table_pipes": dict(table), "chunks_with_amendment_notes": dict(amend),
           "totals": dict(tot), "table_examples": sched_ex}, open("scan_structure.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
print(dict(no_sec), dict(table), dict(amend))
