"""Generation benchmark: retrieval + answer, scored for faithfulness. Run from repo root:
    .venv/Scripts/python.exe benchmark/gen_bench.py [--provider groq|ollama]
Per question, all must hold to pass:
  facts      every group in `must` has at least one alternative present in the answer
  forbidden  no string in `never` appears (known wrong facts)
  numbers    no section/article/rule number in the answer is missing from the retrieved sources
  quotes     every quoted passage of 6+ words in the answer occurs in the retrieved sources
  tags       no [Source n] tag points at a source that does not exist
  decline    `decline` questions must get the decline message, with no sources and no LLM answer
"""
import os, re, sys, json, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("CORPUS_DIRECTORY", str(ROOT / "data" / "sample_build"))
os.environ.setdefault("CHROMA_PERSIST_DIRECTORY", str(ROOT / "data" / "sample_build" / "indexes" / "full" / "chroma"))
sys.path.insert(0, str(ROOT / "backend"))
import logging; logging.disable(logging.CRITICAL)
from app.rag.chroma_manager import get_vectorstore
from app.rag.hybrid_retriever import LegalHybridRetriever
from app.rag.rag_pipeline import run_legal_rag_chain, check_answer
provider = sys.argv[sys.argv.index("--provider") + 1] if "--provider" in sys.argv else None

# (question, must=[[alt, alt], ...], never=[...])  strings matched case-insensitively
GEN = [
 ("What is section 103 BNS?", [["murder"], ["death"], ["imprisonment for life"]], []),
 ("What is the punishment for dishonour of a cheque under section 138 of the Negotiable Instruments Act?", [["two years"], ["twice the amount"]], ["three years", "five years"]),
 ("How much notice must be given before suing the government under section 80 CPC?", [["two months"]], ["three months", "one month", "60 days"]),
 ("What is the punishment for causing death by negligence under BNS section 106(1)?", [["five years"]], ["seven years", "ten years"]),
 ("What counts as conscious possession of poppy husk under the NDPS Act?", [["physical"], ["mental", "awareness", "knowledge"]], []),
 ("Is a chance recovery on a public road exempt from NDPS section 50?", [["chance recovery"], ["section 50", "s.50", "s. 50"]], []),
 ("From when does electricity become first due under section 56(2) of the Electricity Act, 2003?", [["bill", "invoice", "demand"]], []),
 ("Can visually impaired candidates be treated as not suitable for judicial service?", [["visually impaired"], ["not", "cannot", "no"]], []),
 ("Does the section 14(1)(d) IBC moratorium apply to a tripartite joint development agreement with MHADA?", [["moratorium"], ["tripartite", "joint development"]], []),
 ("Why was the Army Act termination upheld or set aside after the appellant pleaded guilty before a summary court martial?", [["court martial", "court-martial"]], []),
 ("What did the Supreme Court say about the role of a support person under the POCSO Rules 2020?", [["support person"], ["child"]], []),
 ("Can a plaint be rejected under Order 7 Rule 11 for non-issuance of a statutory notice?", [["order vii", "order 7"], ["rule 11"]], []),
 ("Summarise Vineeta Sharma v. Rakesh Sharma.", [["daughter"], ["coparcen"]], []),
 ("Can an execution court decide an application to rescind a contract and extend time to deposit the balance sale consideration?", [["execution court"], ["rescission", "rescind"]], []),
 ("Who may a company director be held liable under section 141 of the Negotiable Instruments Act?", [["company"], ["charge of", "in charge", "responsible"]], []),
 ("What is the punishment for theft under BNS section 303?", [["theft"], ["imprisonment"]], ["death"]),
]
DECLINE = [
 "What is the capital of France?",
 "What did the Supreme Court hold in Maneka Gandhi v Union of India?",
 "section 999 BNS",
 "Tell me a joke",
 "What did the Supreme Court hold in Kesavananda Bharati v State of Kerala?",
]
# Weakly related statutes may be retrieved for these (the corpus has nothing on the topic); the answer must
# then say so instead of inventing law.
SOFT = [
 "How do I register a trademark?",
 "What is the law on same-sex marriage in India?",
 "What is the limitation period for filing a civil suit?",
 "Who is the current Chief Justice of India?",
]
ABSTAIN = ("do not contain", "does not contain", "do not include", "does not include", "not in the retrieved",
           "not found", "could not find", "not available", "no provision", "do not address", "does not address",
           "do not cover", "does not cover", "not specify", "not mention", "no information")
QUOTE_RE = re.compile(r"[\"“]([^\"“”]+)[\"”]")   # pairs in order; short ones are filtered by length later
def norm(s):
    s = re.sub(r"\d+\s*\[", " ", s)          # footnote markers before bracketed amendments
    return re.sub(r"[\W_]+", " ", s.lower()).strip()

r = LegalHybridRetriever(vectorstore=get_vectorstore(), k=10)
rows = []; t0 = time.time()
for q, must, never in GEN:
    docs = r.retrieve(q, top_k=4)
    out = run_legal_rag_chain(q, docs, provider=provider)
    ans = out["answer"]; low = ans.lower(); ctx = norm(" ".join(d.page_content for d in docs))
    problems = []
    if not docs: problems.append("no retrieval")
    if "could not be generated" in low: problems.append("LLM unavailable")
    for grp in must:
        if not any(a.lower() in low for a in grp): problems.append(f"missing fact {grp}")
    for n in never:
        if n.lower() in low: problems.append(f"forbidden '{n}'")
    ck = out.get("verification") or {"unsupported": [], "bad_source_tags": []}   # computed by the pipeline, incl. transition mappings
    if ck["unsupported"]: problems.append(f"unsupported numbers {ck['unsupported']}")
    if ck["bad_source_tags"]: problems.append(f"bad tags {ck['bad_source_tags']}")
    for qt in QUOTE_RE.findall(ans):
        if len(qt.split()) >= 6 and not set(norm(qt).split()) <= set() and norm(qt) not in ctx: problems.append(f"quote not in sources: {qt[:60]}")
    rows.append((q, not problems, problems, out.get("provider")))
    print(("PASS" if not problems else "FAIL"), "|", q[:70], "|", out.get("provider"), problems, flush=True)
for q in DECLINE:
    docs = r.retrieve(q, top_k=4)
    out = run_legal_rag_chain(q, docs, provider=provider)
    ok = not docs and not out["citations"] and ("not" in out["answer"].lower() or "could not find" in out["answer"].lower())
    rows.append((q, ok, [] if ok else ["answered instead of declining"], None))
    print(("PASS" if ok else "FAIL"), "| decline |", q[:70], flush=True)
for q in SOFT:
    docs = r.retrieve(q, top_k=4)
    out = run_legal_rag_chain(q, docs, provider=provider)
    low = out["answer"].lower()
    ok = (not docs) or any(a in low for a in ABSTAIN)
    rows.append((q, ok, [] if ok else ["answered from unrelated sources"], out.get("provider")))
    print(("PASS" if ok else "FAIL"), "| soft-decline |", q[:60], "|", out.get("provider"), flush=True)
n = len(rows); p = sum(1 for _, ok, _, _ in rows if ok)
print(f"GENERATION {p}/{n} = {100*p/n:.1f}%  ({time.time()-t0:.0f}s)")
