"""End-to-end checks for ingestion (every input format), metadata, filters, chunk invariants and answer checks.

Run from the repo root (no pytest needed):
    .venv\\Scripts\\python.exe backend/tests/check_pipeline.py [--india-code C:/Projects/india-code-en/laws]

Each check prints PASS/FAIL with the reason; the exit code is the number of failures. Fixtures are generated
in a temporary folder, so nothing in data/ is touched. With --india-code, real India Code files are also used.
"""
import argparse
import json
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.corpus_build.build import process_doc                      # noqa: E402
from app.corpus_build.loaders import load_any, records_to_docs      # noqa: E402

OPTS = {"ocr": "auto", "ocr_text": False, "type_hint": None, "text_field": None, "max_chars": 1500,
        "min_chars": 300, "card": True, "min_words": 25, "vocab_path": None, "min_vocab_share": 0.0,
        "chunker_hash": "test"}
FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  <- {detail}"))
    if not cond:
        FAILS.append(name)


def run(raw, **o):
    row, recs, why = process_doc(raw, {**OPTS, **o})
    return row, recs, why


def invariants(name, recs, row):
    ids = [r["chunk_id"] for r in recs]
    check(f"{name}: unique chunk ids", len(ids) == len(set(ids)), f"{len(ids) - len(set(ids))} duplicates")
    check(f"{name}: no chunk over 1725 chars", all(len(r["text"]) <= 1725 for r in recs),
          max(len(r["text"]) for r in recs))
    check(f"{name}: no empty chunk", all(r["text"].strip() for r in recs))
    check(f"{name}: one overview card", sum(r.get("chunk_kind") == "card" for r in recs) == 1)
    body = sum(len(r["text"]) for r in recs if r.get("chunk_kind") != "card")
    check(f"{name}: text conserved (>=85%)", body >= 0.85 * row["chars"], f"{body}/{row['chars']}")
    check(f"{name}: filter fields on every chunk",
          all(r.get("document_type") and r.get("heading_context") and r.get("status") for r in recs))


ACT_TXT = """THE SAMPLE WIDGETS ACT, 2019
ACT NO. 12 OF 2020
[5th March, 2020.]
An Act to regulate the sale of widgets and for matters connected therewith or incidental thereto.
BE it enacted by Parliament in the Seventieth Year of the Republic of India as follows:—
CHAPTER I
PRELIMINARY
1. Short title, extent and commencement.—(1) This Act may be called the Sample Widgets Act, 2019.
(2) It extends to the whole of India.
2. Definitions.—In this Act, unless the context otherwise requires,—
(a) "widget" means any small mechanical device;
(b) "dealer" means a person who sells widgets.
CHAPTER II
REGULATION
3. Licence.—(1) No dealer shall sell widgets without a licence granted under section 4.
(2) Whoever contravenes sub-section (1) shall be punishable with fine which may extend to ten thousand rupees.
4. Grant of licence.—The licensing authority may grant a licence subject to section 3 and section 5.
5. Appeal.— Any person aggrieved by an order under section 4 may appeal within thirty days.
"""

JUDGMENT_TXT = """IN THE HIGH COURT OF KARNATAKA AT BENGALURU
WRIT PETITION No. 1234 OF 2021
Sunil Rao                                  ...Petitioner
versus
State of Karnataka                         ...Respondent
CORAM: HON'BLE MR. JUSTICE K. S. MURTHY, J.
DATE OF JUDGMENT: 12th January, 2022

ORDER

1. The petitioner challenges the cancellation of his widget licence under Section 3 of the Sample Widgets Act, 2019.

2. The brief facts are that the petitioner was granted a licence in 2019 which was cancelled in 2021.

3. Learned counsel for the petitioner submitted that no notice was issued before cancellation.

4. We have considered the submissions. In our view, cancellation without notice violates Article 14 of the Constitution of India. Reliance is placed on (2018) 5 SCC 100.

5. In view of the above, the writ petition is allowed and the order of cancellation is quashed.
"""


def fixtures(tmp: Path):
    (tmp / "act.txt").write_text(ACT_TXT, encoding="utf-8")
    (tmp / "act_cp1252.txt").write_bytes(ACT_TXT.replace("—", "-").replace('"widget"', "\u201cwidget\u201d")
                                         .encode("cp1252"))
    (tmp / "judgment.txt").write_text(JUDGMENT_TXT, encoding="utf-8")
    (tmp / "plain.md").write_text("# The Sample Widgets Act, 2019\n\n" + ACT_TXT, encoding="utf-8")
    indiacode = ("# Sample Rules, 2021\n\n- **Jurisdiction:** Goa\n- **Type:** Rule\n- **Year:** 2019\n"
                 "- **Act number:** 12\n- **Source:** https://example.invalid/1\n\n---\n\n"
                 "GOVERNMENT OF GOA\nNOTIFICATION\nPanaji, the 3rd March, 2021\n"
                 "In exercise of the powers conferred by section 10 of the Sample Widgets Act, 2019, the Government "
                 "hereby makes the following rules, namely:—\n"
                 "1. Short title.—These rules may be called the Sample Rules, 2021.\n"
                 "2. Fee.—The licence fee shall be one thousand rupees.\n"
                 "3. Renewal.—A licence may be renewed every year.\nIndiaCode\n")
    (tmp / "indiacode.md").write_text(indiacode, encoding="utf-8")
    rec = {"case_name": "Asha Verma vs Union of India", "court": "Supreme Court of India",
           "judgment_date": "2022-09-05T00:00:00Z", "bench": ["X. Y. Rao", "P. Q. Menon"],
           "metadata": {"citation": "2022 INSC 801"},
           "text": ["1. Leave granted. The appellant challenges denial of family pension under the rules.",
                    "2. Learned counsel for the respondent argued that the claim was barred by delay and laches.",
                    "3. We are of the view that pension is a continuing cause of action and delay cannot defeat it.",
                    "4. The appeal is accordingly allowed. No order as to costs."]}
    (tmp / "one.json").write_text(json.dumps(rec), encoding="utf-8")
    (tmp / "wrapped.json").write_text(json.dumps({"data": [rec, {"title": "x", "text": "too short"}]}), encoding="utf-8")
    (tmp / "many.jsonl").write_text("\ufeff" + json.dumps(rec) + "\n\nnot json\n" + json.dumps({**rec, "case_name": "B v. C"}) + "\n",
                                    encoding="utf-8")
    html = ("<html><head><title>Sunil Rao v. State of Karnataka</title><script>var x=1;</script></head><body>"
            "<nav>Home | About</nav>" + "".join(f"<p>{line}</p>" for line in JUDGMENT_TXT.split("\n") if line.strip())
            + "<footer>Copyright</footer></body></html>")
    (tmp / "judgment.html").write_text(html, encoding="utf-8")
    try:
        import docx
        d = docx.Document()
        for line in ACT_TXT.split("\n"):
            d.add_paragraph(line)
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text, t.cell(0, 1).text = "Item", "Fee"
        t.cell(1, 0).text, t.cell(1, 1).text = "Licence", "1000"
        d.save(str(tmp / "act.docx"))
    except Exception as e:
        print("NOTE: docx fixture skipped:", e)
    try:   # a scanned page: an image-only PDF (no text layer)
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (1240, 1754), "white")
        ImageDraw.Draw(img).text((100, 100), "1. Short title.- This Act may be called the Scan Act, 2020.", fill="black")
        img.save(str(tmp / "scanned.pdf"))
    except Exception as e:
        print("NOTE: scanned pdf fixture skipped:", e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--india-code", help="india-code-en laws/ folder for real-file checks")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="ragcheck_"))
    fixtures(tmp)

    def one(name, **o):
        return next(load_any(tmp / name, **o))

    # --- .txt act --------------------------------------------------------------------------------------
    row, recs, why = run(one("act.txt"))
    check("txt act: indexed", why is None, why)
    check("txt act: type act", row["document_type"] == "act", row["document_type"])
    check("txt act: act_year from title (2019, not Act No. year 2020)", row.get("act_year") == 2019, row.get("act_year"))
    check("txt act: act_number '12 of 2020'", row.get("act_number") == "12 of 2020", row.get("act_number"))
    check("txt act: enacted_date", row.get("enacted_date") == "2020-03-05", row.get("enacted_date"))
    check("txt act: long title", (row.get("long_title") or "").startswith("An Act to regulate"), row.get("long_title"))
    secs = [r.get("section_no") for r in recs if r.get("section_no")]
    check("txt act: sections 1-5", sorted(set(secs)) == ["1", "2", "3", "4", "5"], sorted(set(secs)))
    s3 = [r for r in recs if r.get("section_no") == "3"][0]
    check("txt act: chapter on section 3", s3.get("chapter_no") == "II", s3.get("chapter_no"))
    check("txt act: heading of section 3", s3.get("section_heading") == "Licence", s3.get("section_heading"))
    invariants("txt act", recs, row)

    row, recs, why = run(one("act_cp1252.txt"))
    check("cp1252 txt: decoded without replacement chars", why is None and "\ufffd" not in "".join(r["text"] for r in recs))
    check("cp1252 txt: '.-' dash sections found", len({r.get("section_no") for r in recs} - {None}) == 5,
          sorted({r.get("section_no") for r in recs} - {None}))

    # --- markdown --------------------------------------------------------------------------------------
    row, recs, why = run(one("plain.md"))
    check("plain md: title from heading", row["title"].startswith("The Sample Widgets Act"), row["title"])
    row, recs, why = run(one("indiacode.md"))
    check("India Code md: type rule / Goa", (row["document_type"], row["jurisdiction"]) == ("rule", "Goa"),
          (row["document_type"], row["jurisdiction"]))
    check("India Code md: header year goes to parent act", row.get("parent_act_year") == 2019 and not row.get("act_year"),
          (row.get("parent_act_year"), row.get("act_year")))
    check("India Code md: parent act + section from 'powers conferred'",
          row.get("parent_act", "").startswith("Sample Widgets Act") and row.get("parent_sections") == "10",
          (row.get("parent_act"), row.get("parent_sections")))
    check("India Code md: issued date", row.get("issued_date") == "2021-03-03", row.get("issued_date"))
    check("India Code md: watermark removed", all("IndiaCode" not in r["text"] for r in recs))
    check("India Code md: rule numbers", sorted({r.get("rule_no") for r in recs} - {None}) == ["1", "2", "3"],
          sorted({r.get("rule_no") for r in recs} - {None}))

    # --- judgments (txt, html, json, jsonl, API records) ------------------------------------------------
    for name in ("judgment.txt", "judgment.html"):
        row, recs, why = run(one(name))
        check(f"{name}: indexed as judgment", why is None and row["document_type"] == "judgment", why or row["document_type"])
        check(f"{name}: court + level + state",
              (row.get("court_level"), row.get("jurisdiction")) == ("high_court", "Karnataka"),
              (row.get("court"), row.get("court_level"), row.get("jurisdiction")))
        check(f"{name}: parties cleaned", row.get("case_title") == "Sunil Rao v. State of Karnataka", row.get("case_title"))
        check(f"{name}: decision date", row.get("decision_date") == "2022-01-12", row.get("decision_date"))
        check(f"{name}: judge name", row.get("judges") == "K. S. Murthy", row.get("judges"))
        check(f"{name}: outcome allowed", row.get("outcome") == "allowed", row.get("outcome"))
        check(f"{name}: cited case kept separate from own citation",
              "(2018) 5 SCC 100" in (row.get("cases_cited") or "") and not row.get("citation"),
              (row.get("citation"), row.get("cases_cited")))
        roles = {r.get("judgment_role") for r in recs}
        check(f"{name}: rhetorical roles", {"submissions", "analysis", "conclusion"} <= roles, roles)
        if name.endswith(".html"):
            check("html: script/nav/footer dropped", all("var x" not in r["text"] and "Copyright" not in r["text"] for r in recs))
        invariants(name, recs, row)

    docs = list(load_any(tmp / "one.json"))
    row, recs, why = run(docs[0])
    check("json: list-of-paragraphs text + nested metadata", why is None and row.get("citation") == "2022 INSC 801",
          why or row.get("citation"))
    check("json: ISO datetime date", row.get("decision_date") == "2022-09-05", row.get("decision_date"))
    check("json: list bench joined", row.get("judges") == "X. Y. Rao; P. Q. Menon", row.get("judges"))
    check("json: SC -> Central", (row.get("court_level"), row.get("jurisdiction")) == ("supreme_court", "Central"))
    check("json wrapper: {'data': [...]} + short record dropped", len(list(load_any(tmp / "wrapped.json"))) == 1)
    check("jsonl: BOM + blank + bad line tolerated", len(list(load_any(tmp / "many.jsonl"))) == 2)
    api = records_to_docs([json.loads((tmp / "one.json").read_text())], source="court-api")
    check("API records: mapped", len(api) == 1 and api[0].given.get("court") == "Supreme Court of India")
    try:
        records_to_docs([{"title": "no text"}])
        check("API records: all-bad input rejected", False, "no error raised")
    except ValueError:
        check("API records: all-bad input rejected", True)

    # --- docx / scanned pdf -----------------------------------------------------------------------------
    if (tmp / "act.docx").exists():
        row, recs, why = run(one("act.docx"))
        check("docx: sections + table text", why is None and len({r.get("section_no") for r in recs} - {None}) == 5
              and any("Licence | 1000" in r["text"] for r in recs), why)
    if (tmp / "scanned.pdf").exists():
        raw = one("scanned.pdf")
        ok = raw.ocr_pages > 0 or any("no OCR engine" in w for w in raw.warnings)
        check("scanned pdf: OCR ran or a clear warning was recorded", ok, raw.warnings)

    # --- metadata edge cases -----------------------------------------------------------------------------
    from app.corpus_build.metadata import parse_date, canonical_state
    check("date: Vikram Samvat year rejected", parse_date("dated 29-05-2079") is None)
    check("date: '25th March, 2016.'", parse_date("[25th March, 2016.]") == "2016-03-25")
    check("state alias: Orissa -> Odisha", canonical_state("Orissa") == "Odisha")

    # --- query filters ------------------------------------------------------------------------------------
    from app.rag.query_filters import parse_filters, make_predicate
    f = parse_filters("Bombay High Court judgments on bail after 2015")
    check("filters: court/state/type/year", f.jurisdictions == {"Maharashtra"} and f.court_levels == {"high_court"}
          and f.document_types == {"judgment"} and f.year_from == 2015, f)
    check("filters: title year is not a filter", parse_filters("Companies Act, 2013 section 135").year_from is None)
    p = make_predicate(parse_filters("Goa tree felling rules"))
    check("filters: state admits Central, rejects other state",
          p({"jurisdiction": "Central"}) and p({"jurisdiction": "Goa"}) and not p({"jurisdiction": "Kerala"}))
    check("filters: repealed excluded by default", not make_predicate(parse_filters("tree felling"))({"status": "repealed"}))

    # --- answer checks --------------------------------------------------------------------------------------
    from langchain_core.documents import Document
    from app.rag.rag_pipeline import check_answer, format_context, strip_reasoning
    src = [Document(page_content="3. Licence.—No dealer shall sell ...", metadata={
        "act_name": "Sample Widgets Act, 2019", "section_no": "3", "document_type": "act", "jurisdiction": "Goa",
        "status": "repealed"})]
    ctx = format_context(src)
    check("context header: state-only + repealed flags", "Applies: Goa only" in ctx and "STATUS: REPEALED" in ctx, ctx[:200])
    v = check_answer("Section 3 requires a licence [Source 1]; Section 9 adds a fee [Source 4].", src)
    check("answer check: unsupported section + bad tag caught", v["unsupported"] == ["9"] and v["bad_source_tags"] == [4], v)
    check("strip <think>", strip_reasoning("<think>plan</think>Answer") == "Answer")

    # --- real India Code files -----------------------------------------------------------------------------
    if args.india_code:
        root = Path(args.india_code)
        cases = [("Central/Acts/The Aadhaar*", "act", ["8", "33B", "59"]),
                 ("Rajasthan/Acts/THE CONSTITUTION OF INDIA (1950).md", "constitution", ["14", "21", "21A", "32", "370"]),
                 ("Karnataka/Acts/THE KARNATAKA MUNICIPAL CORPORATIONS ACT, 1976*", "act", ["1", "2"])]
        for pat, dtype, want in cases:
            files = [x for x in root.glob(pat) if x.suffix == ".md"]
            if not files:
                print("NOTE: missing", pat)
                continue
            row, recs, why = run(next(load_any(files[0])))
            nums = {r.get("article_no") or r.get("section_no") for r in recs}
            check(f"real {files[0].name[:40]}: type {dtype}", row["document_type"] == dtype, row["document_type"])
            missing = [w for w in want if w not in nums]
            check(f"real {files[0].name[:40]}: provisions {want}", not missing, f"missing {missing}")
            invariants(f"real {files[0].name[:30]}", recs, row)

    print(f"\n{len(FAILS)} failure(s)" + (": " + "; ".join(FAILS) if FAILS else ""))
    return len(FAILS)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(99)
