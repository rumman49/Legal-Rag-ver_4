"""Tests for the general (not example-specific) pipeline improvements. Deterministic.
Run: .venv\\Scripts\\python.exe -m unittest backend.tests.test_general_improvements -v"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="agents_general_")

from langchain_core.documents import Document  # noqa: E402

from app.agents.evidence import EvidenceStore, compress, format_for_prompt, sources_block  # noqa: E402
from app.agents.llm import RunContext  # noqa: E402
from app.agents.research import supervisor_plan  # noqa: E402

FILLER = "This sentence is neutral padding about administration and nothing else. " * 90
LONG = ("12. Offence of using a thing. Whoever uses the thing shall be punished with imprisonment for a term which may "
        "extend to two years. " + FILLER + "Provided that nothing in this section applies to a licensed holder acting in good faith. "
        + FILLER + "Explanation. A licensed holder includes a person authorised in writing.")


def doc(text, **m):
    return Document(page_content=text, metadata={"act_name": "Sample Act, 2000", "document_type": "act", "jurisdiction": "Central",
                                                 "section_no": "12", **m})


def judgment(title, text, part="conclusion", year="2018-08-01"):
    return Document(page_content=text, metadata={"act_name": title, "case_title": title, "document_type": "judgment",
                                                 "judgment_role": part, "court": "Supreme Court of India",
                                                 "decision_date": year, "citation": "(2018) 1 SCC 1"})


class CompressionTests(unittest.TestCase):
    def test_tail_exceptions_survive_compression_that_prefix_truncation_would_lose(self):
        out = compress(LONG, "punishment for using the thing", 700)
        self.assertLessEqual(len(out), 760)
        self.assertIn("punished with imprisonment", out)
        self.assertIn("Provided that nothing in this section applies", out)       # the proviso sits ~4k chars in
        self.assertNotIn("Provided that", " ".join(LONG.split())[:700])           # prefix truncation would have lost it

    def test_short_text_is_untouched(self):
        self.assertEqual(compress("A short provision text.", "q", 500), "A short provision text.")

    def test_legacy_mode_uses_prefix_truncation(self):
        s = EvidenceStore()
        s.add_documents([doc(LONG)], "legislation_research")
        os.environ["LEXCREW_GENERAL"] = "0"
        try:
            old = format_for_prompt(s.items, query="punishment for using the thing")
        finally:
            os.environ.pop("LEXCREW_GENERAL")
        new = format_for_prompt(s.items, query="punishment for using the thing")
        self.assertNotIn("Provided that nothing", old)
        self.assertIn("Provided that nothing", new)


class SlotAllocationTests(unittest.TestCase):
    def store(self):
        s = EvidenceStore()
        s.add_documents([doc("Statute text number %d about some topic." % i, section_no=str(i)) for i in range(1, 6)], "legislation_research")
        s.add_documents([judgment("A v. B", "We hold that the right exists."), judgment("C v. D", "We hold that the duty exists.")], "case_law_research")
        return s

    def test_judgments_are_not_crowded_out_when_the_question_asks_for_them(self):
        top = self.store().top(4, wants_judgments=True)
        self.assertGreaterEqual(sum(e.kind == "judgment" for e in top), 2)
        self.assertEqual(len(top), 4)

    def test_legislation_first_otherwise(self):
        top = self.store().top(4, wants_judgments=False)
        self.assertTrue(all(e.kind == "legislation" for e in top))

    def test_legacy_mode_keeps_old_order(self):
        os.environ["LEXCREW_GENERAL"] = "0"
        try:
            top = self.store().top(4, wants_judgments=True)
        finally:
            os.environ.pop("LEXCREW_GENERAL")
        self.assertTrue(all(e.kind == "legislation" for e in top))


class SourcesAndPlanTests(unittest.TestCase):
    def test_sources_block_shows_case_identity_from_metadata_only(self):
        s = EvidenceStore()
        s.add_documents([judgment("JUSTICE X v. UNION OF INDIA", "We hold that it is valid.", "analysis")], "case_law_research")
        block = sources_block(s.items)
        for piece in ("[E1]", "JUSTICE X v. UNION OF INDIA", "Supreme Court of India", "2018", "(2018) 1 SCC 1", "court's reasoning"):
            self.assertIn(piece, block)

    def test_situation_questions_are_recognised_without_naming_any_act(self):
        for q in ("Police arrested me and asked for money to release me", "my landlord took my deposit and refuses to return it",
                  "someone cheated me in an online purchase"):
            p = supervisor_plan(q, RunContext(llm_fn=lambda *a: "{}"), use_llm=False)
            self.assertTrue(p["scenario"], q)

    def test_direct_and_named_provision_questions_are_not_situations(self):
        for q in ("What is section 303 of the BNS?", "Define theft", "What is the limitation period for a money suit"):
            p = supervisor_plan(q, RunContext(llm_fn=lambda *a: "{}"), use_llm=False)
            self.assertFalse(p["scenario"], q)

    def test_situation_question_gets_issue_queries_from_the_supervisor_and_keeps_the_original(self):
        import json
        calls = []

        def llm(agent, system, user):
            calls.append(agent)
            return json.dumps({"topics": ["criminal"], "sub_questions": ["public servant demanding illegal gratification",
                                                                          "arrest without lawful ground wrongful confinement"]})
        p = supervisor_plan("Police arrested me and asked for money to release me", RunContext(llm_fn=llm))
        self.assertEqual(calls, ["supervisor"])
        self.assertEqual(p["sub_questions"][0], "Police arrested me and asked for money to release me")
        self.assertEqual(len(p["sub_questions"]), 3)

    def test_named_provision_question_makes_no_extra_llm_call(self):
        calls = []
        supervisor_plan("What is the punishment under section 303 BNS?", RunContext(llm_fn=lambda *a: calls.append(a) or "{}"))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
