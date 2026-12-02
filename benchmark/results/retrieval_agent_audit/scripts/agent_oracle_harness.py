"""ISOLATED agent-stage harness (no corpus load, no Chroma, no live server, no Ollama).

Retrieval is replaced by an ORACLE: real indexed chunks of the gold provisions/judgments, merged by the real
CorpusStore.merged() into the same Documents retrieval would return. The LLM is replaced by a recorder that returns
scripted, faithful claims. So everything that is lost or accepted/rejected here is caused by the agent plumbing
(evidence selection, truncation, citation checker, compliance), never by retrieval or by model quality.

State (registry copy, logs, runs, reviews) is written to a scratch AGENT_STATE_DIR, not to data/agents.
usage: agent_oracle_harness.py <scratch_dir>
"""
import json, os, re, shutil, sys, collections
SCR = sys.argv[1]
os.makedirs(SCR + "/agent_state", exist_ok=True)
shutil.copy(r"C:/Projects/Legal-Rag-ver_4/data/agents/state.json", SCR + "/agent_state/state.json")   # read-only copy of live agent config
os.environ["AGENT_STATE_DIR"] = SCR + "/agent_state"
sys.path.insert(0, r"C:/Projects/Legal-Rag-ver_4/backend")
import logging; logging.disable(logging.CRITICAL)
from langchain_core.documents import Document
from app.rag.corpus_store import CorpusStore, _normalize
from app.agents import orchestrator, registry
from app.agents.evidence import EvidenceStore, format_for_prompt, PROMPT_TOTAL_CHARS
from app.agents.reasoning import PROMPT_ITEMS
from app.agents.schemas import Claim, EvidenceItem
from app.agents.verify import verify_claims, match_quote
from app.rag.rag_pipeline import format_context, SOURCE_CHAR_CAP

P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
DOCS = {"96806875faa6": "BNS", "ba721079fbaa": "NI", "5a47d6c8cf39": "RTI", "44024528a251": "IPC", "f746ce46fd79": "CRPC", "3337bae62cf3": "BNSS",
        "d71316718604": "RAJNESH", "b2c5dd99c6c6": "JOSEPH", "1f5a696ede73": "CPA"}
store = CorpusStore()
for line in open(P, encoding="utf8"):
    if line[line.find('"doc_id"') + 10: line.find('"doc_id"') + 22] in DOCS or any(('"doc_id": "%s"' % d) in line for d in DOCS):
        r = json.loads(line)
        if r["doc_id"] in DOCS:
            store._add(Document(page_content=r["text"], metadata=_normalize(r)), r["chunk_id"])
print("mini store chunks:", len(store.docs))


def prov(act_needle, sec):
    return store.find_provisions(act_needle=act_needle, section_no=sec, limit=1)[0]


def jchunk(title_part, role, must):
    for d in store.docs:
        m = d.metadata
        if m.get("document_type") == "judgment" and title_part in (m.get("act_name") or "").upper() and m.get("judgment_role") == role and re.search(must, d.page_content, re.I):
            return store.merged(d)
    raise KeyError((title_part, role, must))


def qt(doc, start, n=12):
    """verbatim n-word quote starting at `start` (raw substring of the evidence text)."""
    t = doc.page_content; i = t.lower().find(start.lower())
    assert i >= 0, (start, t[:80])
    words = t[i:].split()[:n]
    return " ".join(words)


class OracleRetriever:
    def __init__(self, leg=(), rules=(), judg=()):
        self.leg, self.rules, self.judg = list(leg), list(rules), list(judg)
        self.calls = []

    def retrieve(self, query, top_k=4, filters=None):
        types = set(getattr(filters, "document_types", set()) or set())
        kind = "judg" if "judgment" in types else ("rules" if types & {"rule", "regulation", "notification", "circular"} else "leg")
        self.calls.append({"agent_kind": kind, "top_k": top_k})
        return [Document(page_content=d.page_content, metadata=dict(d.metadata)) for d in {"judg": self.judg, "rules": self.rules, "leg": self.leg}[kind][:top_k]]


class Recorder:
    """Stand-in LLM. Records the exact (system,user) text every agent receives; returns scripted JSON."""
    def __init__(self, analysis_claims, objections=None, revised=None):
        self.calls = []; self.analysis_claims = analysis_claims; self.objections = objections or []; self.revised = revised; self.n_analysis = 0

    def __call__(self, agent_id, system, user):
        self.calls.append({"agent": agent_id, "system_chars": len(system), "user": user})
        if agent_id == "supervisor":
            return json.dumps({"topics": ["criminal"], "sub_questions": []})
        if agent_id == "legal_analysis":
            self.n_analysis += 1
            cl = self.revised if (self.n_analysis > 1 and self.revised is not None) else self.analysis_claims
            return json.dumps({"claims": cl, "caveats": []})
        if agent_id == "opposing_counsel":
            return json.dumps({"objections": self.objections})
        return json.dumps({"explanation": "x"})


def prompt_view(user_prompt, evidence_items, must):
    """What part of each evidence item is inside the prompt the agent really received."""
    out = []
    for e in evidence_items:
        m = re.search(r"\[%s\][^\n]*\n<<<EVIDENCE_TEXT\n(.*?)\nEVIDENCE_TEXT>>>" % e.id, user_prompt, re.S)
        shown = m.group(1) if m else None
        full = " ".join(e.text.split())
        out.append({"id": e.id, "kind": e.kind, "label": e.label()[:70], "part": e.judgment_part, "full_chars": len(full),
                    "in_prompt": shown is not None, "shown_chars": len(shown) if shown else 0,
                    "pct_of_full": round(100 * len(shown) / len(full)) if shown else 0})
    out_must = {s: any(s.lower() in (re.sub(r"\s+", " ", user_prompt)).lower() for _ in [0]) for s in must}
    return out, out_must


def run(name, question, retr, claims, must=(), objections=None, revised=None):
    rec = Recorder(claims, objections, revised)
    res = orchestrator.run_multi_agent(question, retriever=retr, llm_fn=rec)
    # rebuild the evidence store the way research did, to know full texts
    ev = EvidenceStore()
    for kind, docs in (("leg", retr.leg), ("rules", retr.rules), ("judg", retr.judg)):
        pass
    items = []
    for e in res["evidence"]:
        items.append(e)
    ana = [c for c in rec.calls if c["agent"] == "legal_analysis"]
    opp = [c for c in rec.calls if c["agent"] == "opposing_counsel"]
    # full evidence for prompt analysis: re-create store from retriever outputs in plan order
    st = EvidenceStore()
    for docs, agent, kinds in ((retr.leg, "legislation_research", {"legislation"}), (retr.rules, "rules_research", {"rule"}), (retr.judg, "case_law_research", {"judgment"})):
        st.add_documents(docs[:4], agent, kinds)
    pv, pm = prompt_view(ana[0]["user"], st.items, must) if ana else ([], {})
    return {"scenario": name, "question": question, "status": res["status"], "plan_agents": res["plan"]["agents"] if res.get("plan") else None,
            "retriever_calls": retr.calls, "evidence_items": len(st.items), "evidence_by_kind": {k: len(st.of_kind(k)) for k in ("legislation", "rule", "judgment")},
            "analysis_prompt_chars": len(ana[0]["user"]) if ana else None, "analysis_system_chars": ana[0]["system_chars"] if ana else None,
            "analysis_sees_items": [x for x in pv if x["in_prompt"]], "analysis_does_not_see": [x["id"] + ":" + x["kind"] for x in pv if not x["in_prompt"]],
            "required_strings_in_analysis_prompt": pm, "opposing_prompt_same_evidence": (opp[0]["user"].split("DRAFT CLAIMS")[0] == ana[0]["user"].split("DRAFT CLAIMS")[0].replace("Question", "Question") if opp else None) if opp else "opposing skipped",
            "llm_calls": res["llm_calls"], "verified_claims": res.get("claims"), "rejected_claims": res.get("rejected_claims"),
            "compliance": {k: res["compliance"][k] for k in ("risk", "requires_human_review", "review_reasons", "flags")} if res.get("compliance") else None,
            "final_answer": res["answer"], "answer_chars": len(res["answer"]), "trace": [t for t in res["trace"] if t["agent"] in ("citation_checker", "compliance", "legal_analysis")]}


out = {"config": {"PROMPT_ITEMS": PROMPT_ITEMS, "PROMPT_TOTAL_CHARS": PROMPT_TOTAL_CHARS, "SOURCE_CHAR_CAP": SOURCE_CHAR_CAP,
                  "num_ctx": registry.global_settings().num_ctx, "shared_model": registry.global_settings().shared_model,
                  "max_revision_cycles": registry.global_settings().max_revision_cycles,
                  "agent_max_tokens": {a.id: a.max_tokens for a in registry.list_agents()}}, "scenarios": []}

# ---- S1 direct legislation, proviso must survive -------------------------------------------------------------
ni138 = prov("negotiable instruments act", "138")
c = [{"text": "A cheque returned unpaid for insufficiency of funds is an offence punishable with imprisonment up to two years, or fine up to twice the cheque amount, or both.", "evidence_ids": ["E1"], "quote": qt(ni138, "punished with imprisonment for")},
     {"text": "The section applies only if the cheque was presented within six months and the payee gave notice in writing within thirty days.", "evidence_ids": ["E1"], "quote": qt(ni138, "the cheque has been presented to the bank within")}]
out["scenarios"].append(run("S1_direct_ni138", "What does section 138 of the Negotiable Instruments Act say?", OracleRetriever(leg=[ni138]), c, must=("thirty days", "fifteen days", "Explanation")))

# ---- S2 exceptions: BNS 101 is 5438 chars --------------------------------------------------------------------
bns101 = prov("bharatiya nyaya sanhita", "101")
c = [{"text": "Culpable homicide is murder if the act is done with the intention of causing death.", "evidence_ids": ["E1"], "quote": qt(bns101, "if the act by which the death is caused is done with the intention of causing death")}]
out["scenarios"].append(run("S2_exception_bns101", "What are the exceptions under which culpable homicide is not murder in the BNS?", OracleRetriever(leg=[bns101]), c, must=("Exception 1", "Exception 5", "grave and sudden provocation")))

# ---- S3 multi-section ----------------------------------------------------------------------------------------
b103, b104 = prov("bharatiya nyaya sanhita", "103"), prov("bharatiya nyaya sanhita", "104")
c = [{"text": "Whoever commits murder shall be punished with death or imprisonment for life and fine.", "evidence_ids": ["E1"], "quote": qt(b103, "Whoever commits murder shall be punished")},
     {"text": "A person already under sentence of imprisonment for life who commits murder shall be punished with death or life imprisonment.", "evidence_ids": ["E2"], "quote": qt(b104, "Whoever, being under sentence", 10)}]
out["scenarios"].append(run("S3_multi_bns103_104", "Explain sections 103 and 104 of the BNS", OracleRetriever(leg=[b103, b104]), c, must=("imprisonment for life",)))

# ---- S4 legislation + case law: 4 legislation items push judgments out of the 4-item prompt -------------------
crpc125 = prov("code of criminal procedure", "125")
bnss144 = prov("bharatiya nagarik suraksha", "144")
extra1, extra2 = prov("code of criminal procedure", "126"), prov("bharatiya nagarik suraksha", "145")
ra = jchunk("RAJNESH", "analysis", r"interim maintenance")
rs = jchunk("JOSEPH", "submissions", r"learned|counsel|submit")
c = [{"text": "A magistrate may order a person with sufficient means to pay monthly maintenance to a wife unable to maintain herself.", "evidence_ids": ["E1"], "quote": qt(crpc125, "to pay a monthly allowance", 8) if "to pay a monthly allowance" in crpc125.page_content.lower() else qt(crpc125, "125", 8)},
     {"text": "The Supreme Court laid down guidelines on interim maintenance.", "evidence_ids": ["E5"], "quote": qt(ra, "interim maintenance", 8)}]
out["scenarios"].append(run("S4_law_and_case", "Is a wife entitled to interim maintenance under section 125 CrPC and what did the Supreme Court say about it?",
                            OracleRetriever(leg=[crpc125, bnss144, extra1, extra2], judg=[ra, rs]), c, must=("interim maintenance",)))

# ---- S5 proviso-heavy RTI s8 (3 chunks, ~3.6k chars) ---------------------------------------------------------
rti8 = prov("right to information act", "8")
c = [{"text": "There is no obligation to give information that would prejudicially affect the sovereignty and integrity of India.", "evidence_ids": ["E1"], "quote": qt(rti8, "disclosure of which would prejudicially affect the sovereignty", 10)}]
out["scenarios"].append(run("S5_proviso_rti8", "What exemptions from disclosure does section 8 of the Right to Information Act provide?", OracleRetriever(leg=[rti8]), c, must=("State Legislature", "personal information", "cabinet papers")))

# ---- S6 revision cycle can discard verified claims ------------------------------------------------------------
good = [{"text": "Whoever commits murder shall be punished with death or imprisonment for life and fine.", "evidence_ids": ["E1"], "quote": qt(b103, "Whoever commits murder shall be punished")},
        {"text": "A group of five or more persons acting in concert who commit murder on the ground of race, caste or community is also punished with death or life imprisonment.", "evidence_ids": ["E1"], "quote": qt(b103, "When a group of five or more persons", 14)},
        {"text": "A person under sentence of imprisonment for life who commits murder is punished under section 104.", "evidence_ids": ["E2"], "quote": qt(b104, "Whoever, being under sentence", 10)}]
revised = good[:1]
out["scenarios"].append(run("S6_revision_drops_verified_claims", "What is the punishment for murder, and for murder by a person already serving a life sentence, under the BNS?", OracleRetriever(leg=[b103, b104]), good,
                            objections=[{"issue": "Draft may overstate the scope of section 104", "severity": "medium", "evidence_ids": ["E2"]}], revised=revised))

# ---- S7 insufficient evidence ---------------------------------------------------------------------------------
out["scenarios"].append(run("S7_no_evidence", "What does section 999 of the BNS say?", OracleRetriever(), []))

# ---- Citation checker probes (deterministic, real evidence text) ----------------------------------------------
def ev_item(i, doc, kind="legislation", part=""):
    return EvidenceItem(id=i, kind=kind, title=doc.metadata.get("act_name", ""), provision="", text=doc.page_content, judgment_part=part,
                        citation="x" if kind == "judgment" else "", meta={})
E = [ev_item("E1", ni138), ev_item("E2", b103), ev_item("E3", ra, "judgment", "analysis"), ev_item("E4", rs, "judgment", "submissions")]
q138 = qt(ni138, "punished with imprisonment for")
probes = [
 ("P1 faithful claim", Claim(text="The offence is punishable with imprisonment up to two years or fine up to twice the cheque amount or both.", evidence_ids=["E1"], quote=q138), True),
 ("P2 negation inverted (claim says the opposite, quote real)", Claim(text="A dishonoured cheque is not punishable with imprisonment under this section.", evidence_ids=["E1"], quote=q138), False),
 ("P3 wrong penalty number that exists elsewhere in text (15)", Claim(text="The offence is punishable with imprisonment up to fifteen years.", evidence_ids=["E1"], quote=q138), False),
 ("P4 qualification dropped (applies whenever cheque returned)", Claim(text="Section 138 applies whenever a cheque is returned unpaid by the bank.", evidence_ids=["E1"], quote=qt(ni138, "returned by the bank unpaid", 8)), False),
 ("P5 non-existent section 999", Claim(text="Section 999 of the Negotiable Instruments Act punishes forgery of cheques.", evidence_ids=["E1"], quote=q138), False),
 ("P6 quote from a different evidence item than cited", Claim(text="Murder is punished with death or life imprisonment.", evidence_ids=["E1"], quote=qt(b103, "Whoever commits murder shall be punished")), False),
 ("P7 holding cited to counsel submissions only", Claim(text="The Court held that the husband must pay interim maintenance.", evidence_ids=["E4"], quote=" ".join(rs.page_content.split()[:9])), False),
 ("P8 holding cited to submissions + an unrelated analysis item (E3)", Claim(text="The Court held that the husband must pay interim maintenance.", evidence_ids=["E4", "E3"], quote=" ".join(rs.page_content.split()[:9])), False),
 ("P9 wrong act for a real provision (attributes NI 138 text to BNS)", Claim(text="Under the Bharatiya Nyaya Sanhita, 2023 a dishonoured cheque is punishable with imprisonment up to two years.", evidence_ids=["E1"], quote=q138), False),
 ("P10 paraphrase with reversed party (drawer/payee swapped)", Claim(text="The payee commits an offence if the payee's cheque is returned unpaid for insufficiency of funds.", evidence_ids=["E1"], quote=q138), False),
]
res = []
for name, cl, should_accept in probes:
    ok, bad = verify_claims([cl], E)
    res.append({"probe": name, "accepted": bool(ok), "reasons": (bad[0].reasons if bad else []), "should_be_accepted": should_accept, "checker_correct": bool(ok) == should_accept})
out["citation_checker_probes"] = res

# ---- Generation-path truncation on the same oracle documents (format_context) ----------------------------------
gen = []
for name, d, must in (("NI s138", ni138, ["thirty days", "fifteen days", "Explanation"]), ("BNS s101", bns101, ["Exception 1", "Exception 5", "consent"]),
                      ("RTI s8", rti8, ["personal information", "State Legislature", "cabinet papers"]), ("BNS s103", b103, ["five or more persons"]), ("CRPC s125", crpc125, ["Explanation", "Provided"])):
    ctx = format_context([d])
    body = ctx.split("---\n", 1)[1] if "---\n" in ctx else ctx
    gen.append({"provision": name, "full_chars": len(d.page_content), "shown_chars": len(body), "pct_shown": round(100 * len(body) / len(d.page_content)),
                "required_present_full": {s: s.lower() in d.page_content.lower() for s in must},
                "required_present_in_llm_context": {s: s.lower() in body.lower() for s in must}, "truncation_marker_shown_to_model": body.rstrip().endswith("…")})
out["generation_context_truncation"] = gen
json.dump(out, open("agent_oracle_results.json", "w", encoding="utf8"), ensure_ascii=False, indent=1, default=str)
print("ok")
