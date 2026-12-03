"""Tests for the multi-agent reengineering: structured claims, Nexus budget, Counterpoint quotes, CiteProof relevance and case identity,
final validation, research-failure propagation, invalid JSON / timeouts. Deterministic (scripted model, fake retriever).
Run: .venv\\Scripts\\python.exe -m unittest backend.tests.test_reengineering -v"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="agents_reeng_")

import httpx  # noqa: E402
from langchain_core.documents import Document  # noqa: E402

from app.agents.evidence import EvidenceStore  # noqa: E402
from app.agents.final_validation import check_answer_text, validate_final_claims  # noqa: E402
from app.agents.llm import RunContext, call_agent  # noqa: E402
from app.agents.orchestrator import run_multi_agent  # noqa: E402
from app.agents.reasoning import run_opposing  # noqa: E402
from app.agents.schemas import Claim, ExplainerOutput  # noqa: E402
from app.agents.verify import check_claim, verify_claims  # noqa: E402

THEFT = ("303. Theft.-(1) Whoever, intending to take dishonestly any movable property out of the possession of any person "
         "is said to commit theft. (2) Whoever commits theft shall be punished with imprisonment of either description for "
         "a term which may extend to three years, or with fine, or with both.")


def statute(text=THEFT, **m):
    return Document(page_content=text, metadata={"act_name": "The Bharatiya Nyaya Sanhita, 2023", "document_type": "act", "jurisdiction": "Central",
                                                 "section_no": "303", "doc_id": "bns2023", "page_start": 120, "page_end": 121, "act_year": "2023", **m})


def judgment(title, text, part="analysis"):
    return Document(page_content=text, metadata={"act_name": title, "case_title": title, "document_type": "judgment", "judgment_role": part,
                                                 "court": "Supreme Court of India", "decision_date": "2014-07-02", "citation": "2014 INSC 463",
                                                 "doc_id": "j-" + title[:6]})


def store(*docs):
    s = EvidenceStore()
    s.add_documents(list(docs), "legislation_research")
    return s


class Retr:
    def __init__(self, docs):
        self.docs = docs

    def retrieve(self, q, top_k=4, filters=None):
        return self.docs


GOOD = {"claims": [{"text": "Theft is punishable with imprisonment up to three years, or fine, or both", "evidence_ids": ["E1"],
                    "quote": "imprisonment of either description for a term which may extend to three years"}]}


def script(analysis=GOOD, opposing=None, counts=None):
    def fn(agent, system, user):
        if counts is not None:
            counts.append(agent)
        if agent == "legal_analysis":
            return json.dumps(analysis)
        if agent == "opposing_counsel":
            return json.dumps(opposing or {"objections": []})
        return json.dumps({"topics": ["criminal"], "sub_questions": []})
    return fn


class StructuredPacketTests(unittest.TestCase):
    def test_claim_ids_are_stable_and_audit_carries_provenance(self):
        r = run_multi_agent("What is the punishment for theft under section 303 BNS?", retriever=Retr([statute()]), llm_fn=script())
        audit = r["claim_audit"]
        self.assertTrue(audit and all(a["claim_id"] for a in audit))
        self.assertEqual([c["claim_id"] for c in r["claims"]], [a["claim_id"] for a in audit if a["status"] == "verified"])
        src = audit[0]["sources"][0]
        self.assertEqual((src["doc_id"], src["pages"], src["version"], src["evidence_id"]), ("bns2023", [120, 121], "2023", "E1"))
        self.assertIn("confidence", r["claims"][0])

    def test_model_confidence_is_recorded_but_never_verifies(self):
        c = Claim(text="Theft is punishable with death", evidence_ids=["E1"], confidence="high")
        v = check_claim(c, store(statute()).by_id())
        self.assertFalse(v.supported)
        self.assertEqual(v.claim.confidence, "high")


class BudgetAndErrorTests(unittest.TestCase):
    def test_budget_exhausted_skips_counterpoint_with_a_true_reason(self):
        counts = []
        r = run_multi_agent("What does the Bharatiya Nyaya Sanhita say about punishment for theft and fine?", retriever=Retr([statute()]),
                            llm_fn=script(counts=counts))
        self.assertLessEqual(counts.count("legal_analysis") + counts.count("opposing_counsel"), r["plan"]["budget"]["max_llm_calls"])

    def test_ctx_can_call_respects_budget_and_deadline(self):
        ctx = RunContext(llm_fn=lambda *a: "{}")
        ctx.max_calls, ctx.llm_calls = 2, 2
        self.assertFalse(ctx.can_call())
        ctx.max_calls, ctx.deadline = 5, 1.0
        self.assertFalse(ctx.can_call())

    def test_non_essential_call_is_refused_when_budget_is_gone_but_essential_runs(self):
        ctx = RunContext(llm_fn=lambda *a: json.dumps({"explanation": "x"}))
        ctx.max_calls, ctx.llm_calls = 1, 1
        out, err = call_agent(ctx, "explainer", "u", ExplainerOutput)
        self.assertIsNone(out)
        self.assertIn("budget", err)
        out, err = call_agent(ctx, "explainer", "u", ExplainerOutput, essential=True)
        self.assertIsNotNone(out)

    def test_timeout_is_not_retried(self):
        calls = []

        def timeout(agent, system, user):
            calls.append(agent)
            raise httpx.ReadTimeout("timed out")
        out, err = call_agent(RunContext(llm_fn=timeout), "legal_analysis", "u", ExplainerOutput, essential=True)
        self.assertIsNone(out)
        self.assertEqual(len(calls), 1)                      # the logs showed 18 timeouts x 150 s; a second attempt only doubles the wait

    def test_invalid_json_is_retried_once_then_falls_back_to_quoted_evidence(self):
        r = run_multi_agent("What is the punishment for theft under section 303 BNS?", retriever=Retr([statute()]), llm_fn=lambda *a: "not json at all")
        self.assertEqual(r["status"], "answered")
        self.assertIn("three years", r["answer"])

    def test_model_timeout_still_produces_a_verified_answer_quickly(self):
        def timeout(agent, system, user):
            raise httpx.ReadTimeout("timed out")
        r = run_multi_agent("What is the punishment for theft under section 303 BNS?", retriever=Retr([statute()]), llm_fn=timeout)
        self.assertEqual(r["status"], "answered")
        self.assertLessEqual(r["llm_calls"], 2)

    def test_research_failure_is_reported_not_silent(self):
        class Flaky:
            def retrieve(self, q, top_k=4, filters=None):
                if filters is not None and "judgment" in (filters.document_types or set()):
                    raise RuntimeError("index offline")
                return [statute()]
        r = run_multi_agent("What do Supreme Court judgments say about the punishment for theft?", retriever=Flaky(), llm_fn=script())
        self.assertTrue(any("failed" in f and "incomplete" in f for f in r["compliance"]["flags"]), r["compliance"]["flags"])


class CounterpointTests(unittest.TestCase):
    def run_oc(self, objection):
        s = store(statute())
        return run_opposing(RunContext(llm_fn=script(opposing={"objections": [objection]})), "q", s, [Claim(text="Theft is punishable", evidence_ids=["E1"])])

    def test_objection_with_a_verbatim_quote_keeps_its_severity(self):
        o = self.run_oc({"issue": "Ignores the fine alternative", "severity": "high", "evidence_ids": ["E1"],
                         "quote": "imprisonment of either description for a term which may extend to three years, or with fine"})[0]
        self.assertEqual(o.severity, "high")

    def test_objection_without_a_quote_cannot_be_high(self):
        o = self.run_oc({"issue": "This is wrong", "severity": "high", "evidence_ids": ["E1"]})[0]
        self.assertEqual(o.severity, "low")
        self.assertIn("no verifiable evidence quote", o.issue)

    def test_objection_with_an_invented_quote_is_downgraded(self):
        o = self.run_oc({"issue": "Invented", "severity": "high", "evidence_ids": ["E1"],
                         "quote": "the offender shall be imprisoned for life without any possibility of release"})[0]
        self.assertEqual(o.severity, "low")


class CiteProofTests(unittest.TestCase):
    def judgments(self, title="SUBHASH KASHINATH MAHAJAN v. STATE OF MAHARASHTRA"):
        s = EvidenceStore()
        s.add_documents([judgment(title, "Arrest brings humiliation, curtails freedom and casts scars forever. The power must be used with caution.")],
                        "case_law_research")
        return s

    def test_claim_naming_a_case_that_is_not_the_cited_judgment_is_rejected(self):
        c = Claim(text="Arnesh Kumar observed that arrest brings humiliation and curtails freedom", evidence_ids=["E1"])
        v = check_claim(c, self.judgments().by_id())
        self.assertEqual(v.status, "rejected")
        self.assertTrue(any("named as the source of a holding" in r for r in v.reasons), v.reasons)

    def test_same_claim_passes_when_the_cited_judgment_is_that_case(self):
        c = Claim(text="Arnesh Kumar observed that arrest brings humiliation and curtails freedom", evidence_ids=["E1"])
        v = check_claim(c, self.judgments("ARNESH KUMAR v. STATE OF BIHAR & ANR").by_id())
        self.assertTrue(v.supported, v.reasons)

    def test_generic_court_subject_is_not_treated_as_a_case_name(self):
        c = Claim(text="The Supreme Court observed that arrest brings humiliation and curtails freedom", evidence_ids=["E1"])
        self.assertTrue(check_claim(c, self.judgments().by_id()).supported)

    def test_relevant_judgment_claim_passes_and_off_topic_one_is_held_back(self):
        s = EvidenceStore()
        s.add_documents([judgment("A v. B", "The petitioners challenged the Aadhaar scheme and the rules framed under it. We hold that privacy is protected under Article 21 of the Constitution.")],
                        "case_law_research")
        q = "What did the court hold about the right to privacy?"
        on = check_claim(Claim(text="We hold that privacy is protected under Article 21 of the Constitution", evidence_ids=["E1"]), s.by_id(), None, q)
        off = check_claim(Claim(text="The petitioners challenged the Aadhaar scheme and the rules framed under it", evidence_ids=["E1"]), s.by_id(), None, q)
        self.assertTrue(on.supported, on.reasons)
        self.assertEqual(off.status, "needs_check")
        self.assertIn("does not address the question", off.reasons[0])

    def test_relevance_gate_does_not_touch_statute_claims(self):
        v = check_claim(Claim(text="Theft is punishable with imprisonment up to three years", evidence_ids=["E1"]), store(statute()).by_id(), None,
                        "someone took my phone what happens")
        self.assertTrue(v.supported, v.reasons)


class FinalValidationTests(unittest.TestCase):
    def test_claim_identical_to_a_rejected_claim_is_removed(self):
        s = store(statute())
        ok, _ = verify_claims([Claim(text="Theft is punishable with imprisonment up to three years", evidence_ids=["E1"], claim_id="C1")], s.items)
        from app.agents.schemas import ClaimVerdict
        rej = [ClaimVerdict(claim=Claim(text="theft is punishable with imprisonment up to  three years", evidence_ids=["E1"]), supported=False, status="rejected")]
        keep, viol = validate_final_claims(ok, rej, s.items)
        self.assertEqual(keep, [])
        self.assertTrue(viol)

    def test_reverification_removes_a_claim_that_no_longer_passes(self):
        s = store(statute())
        ok, _ = verify_claims([Claim(text="Theft is punishable with imprisonment up to three years", evidence_ids=["E1"])], s.items)
        ok[0].claim.text = "Theft is punishable with imprisonment up to nine years"       # tampered after verification
        keep, viol = validate_final_claims(ok, [], s.items)
        self.assertEqual(keep, [])
        self.assertIn("failed final re-verification", viol[0])

    def test_answer_text_never_keeps_a_citation_without_a_verified_claim(self):
        s = store(statute())
        ok, _ = verify_claims([Claim(text="Theft is punishable with imprisonment up to three years", evidence_ids=["E1"])], s.items)
        text = "- Theft is punishable up to three years. [E1]\n- An unverified statement. [E7]\n- Mixed. [E1, E9]"
        out, viol = check_answer_text(text, ok)
        self.assertNotIn("E7", out)
        self.assertNotIn("E9", out)
        self.assertIn("[E1]", out)
        self.assertEqual(len(viol), 3)       # two bad tags + one statement left without any citation

    def test_pipeline_answer_has_only_verified_citations(self):
        r = run_multi_agent("What is the punishment for theft under section 303 BNS?", retriever=Retr([statute()]), llm_fn=script())
        import re
        used = {i for a in r["claim_audit"] if a["status"] == "verified" for i in a["evidence_ids"]}
        self.assertTrue(set(re.findall(r"E\d+", r["answer"])) <= used)
        self.assertTrue(r["final_validation"]["ok"])


if __name__ == "__main__":
    unittest.main()


class GpuGuardTests(unittest.TestCase):
    """The ablation lost 76 retrievals to CUDA out-of-memory raised by parallel research threads."""

    def test_transient_oom_is_retried_once_and_succeeds(self):
        from app.rag.gpu_guard import STATS, guarded
        n = {"c": 0}

        def fn():
            n["c"] += 1
            if n["c"] == 1:
                raise RuntimeError("CUDA error: out of memory")
            return "ok"
        before = STATS["oom_retries"]
        self.assertEqual(guarded(fn), "ok")
        self.assertEqual((n["c"], STATS["oom_retries"] - before), (2, 1))

    def test_persistent_oom_is_raised_not_swallowed(self):
        from app.rag.gpu_guard import guarded

        def fn():
            raise RuntimeError("cudaErrorMemoryAllocation")
        with self.assertRaises(RuntimeError):
            guarded(fn)

    def test_other_errors_are_not_retried(self):
        from app.rag.gpu_guard import guarded
        n = {"c": 0}

        def fn():
            n["c"] += 1
            raise ValueError("bad input")
        with self.assertRaises(ValueError):
            guarded(fn)
        self.assertEqual(n["c"], 1)

    def test_gpu_calls_never_overlap_across_threads(self):
        import threading
        import time
        from app.rag.gpu_guard import guarded
        active, peak = {"n": 0}, {"n": 0}

        def fn():
            active["n"] += 1
            peak["n"] = max(peak["n"], active["n"])
            time.sleep(0.05)
            active["n"] -= 1
        ts = [threading.Thread(target=lambda: guarded(fn)) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(peak["n"], 1)


class PenaltyAndJudgmentActTests(unittest.TestCase):
    def test_penalty_term_missing_from_the_evidence_is_a_hard_rejection(self):
        v = check_claim(Claim(text="Theft is punishable with death", evidence_ids=["E1"]), store(statute()).by_id())
        self.assertEqual(v.status, "rejected")
        self.assertTrue(any("penalty term 'death'" in r for r in v.reasons), v.reasons)

    def test_penalty_term_present_in_the_evidence_is_fine(self):
        v = check_claim(Claim(text="Theft is punishable with imprisonment or fine", evidence_ids=["E1"]), store(statute()).by_id())
        self.assertTrue(v.supported, v.reasons)

    def judg(self, text):
        s = EvidenceStore()
        s.add_documents([judgment("A v. B", text)], "case_law_research")
        return s.by_id()

    def test_judgment_restating_the_same_act_is_accepted(self):
        ev = self.judg("The accused was charged under section 406 of the Indian Penal Code for criminal breach of trust.")
        c = Claim(text="The accused was charged under section 406 of the Indian Penal Code for criminal breach of trust", evidence_ids=["E1"])
        self.assertTrue(check_claim(c, ev).supported)

    def test_judgment_citing_the_ipc_cannot_support_a_bns_section(self):
        ev = self.judg("The accused was charged under section 406 of the Indian Penal Code for criminal breach of trust.")
        c = Claim(text="The accused was charged under section 406 of the Bharatiya Nyaya Sanhita for criminal breach of trust", evidence_ids=["E1"])
        v = check_claim(c, ev)
        self.assertFalse(v.supported)
        self.assertTrue(any("attributed" in r or "not in cited" in r for r in v.reasons), v.reasons)
