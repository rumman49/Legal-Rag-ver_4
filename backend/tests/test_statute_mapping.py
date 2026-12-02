"""Tests for the historical<->current statute mapping layer. Deterministic: statute texts come from a fake getter.
Run: .venv\\Scripts\\python.exe -m unittest backend.tests.test_statute_mapping -v"""
import csv
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="agents_map_")

from app.rag import statute_mapping as sm  # noqa: E402

TEXTS = {
    ("IPC", "379"): ("Punishment for theft", "Whoever commits theft shall be punished with imprisonment of either description for a term which may extend to three years, or with fine, or with both."),
    ("BNS", "303"): ("Theft", "Whoever commits theft shall be punished with imprisonment of either description for a term which may extend to three years, or with fine, or with both."),
    ("IPC", "420"): ("Cheating and dishonestly inducing delivery of property", "Whoever cheats shall be punished with imprisonment for a term which may extend to seven years and shall also be liable to fine."),
    ("BNS", "318"): ("Cheating", "Whoever cheats shall be punished with imprisonment for a term which may extend to seven years and shall also be liable to fine."),
    ("IPC", "506"): ("Punishment for criminal intimidation", "Whoever commits criminal intimidation shall be punished with imprisonment for a term which may extend to two years, or with fine, or with both."),
    ("BNS", "351"): ("Criminal intimidation", "Whoever commits criminal intimidation shall be punished with imprisonment for a term which may extend to seven years, or with fine, or with both."),
    ("IPC", "1"): ("Title and extent of operation of the Code", "This Act shall be called the Indian Penal Code and shall extend to the whole of India."),
    ("BNS", "1"): ("Short title, commencement and application", "This Sanhita may be called the Bharatiya Nyaya Sanhita and shall come into force on such date."),
}


def getter(act, section):
    return TEXTS.get((act, section))


def row(pair, fs, fh, ts, th, rel, summary="", prov=None):
    return {"pair": pair, "from_act": "", "from_section": fs, "from_heading": fh, "to_act": "", "to_section": ts, "to_heading": th,
            "relation": rel, "confidence_score": "1.0", "to_provision": prov or ts, "change_summary": summary}


class CrossCheckTests(unittest.TestCase):
    def test_same_text_same_numbers_is_exact_and_unchanged(self):
        m = sm.cross_check(row("ipc-bns", "379", "Punishment for theft", "303", "Theft", "same"), getter)
        self.assertEqual(m.relation, "exact")
        self.assertEqual(m.change["legal_position"], "unchanged")
        self.assertFalse(m.human_verified)
        self.assertEqual(m.status, "machine_cross_checked")

    def test_section_numbers_are_not_assumed_equal(self):
        self.assertNotEqual(sm.cross_check(row("ipc-bns", "379", "Theft", "303", "Theft", "same"), getter).current_sections,
                            ["379"])
        self.assertEqual(sm.lookup("IPC", "303", [m.__dict__ for m in []]), [])

    def test_table_says_same_but_the_penalty_changed_is_not_exact(self):
        m = sm.cross_check(row("ipc-bns", "506", "Criminal intimidation", "351", "Criminal intimidation", "same"), getter)
        self.assertNotEqual(m.relation, "exact")
        self.assertTrue(m.change["numbers_changed"])
        self.assertIn("2 year", m.change["quantities_in_original_only"])
        self.assertIn("7 year", m.change["quantities_in_current_only"])
        self.assertIn("changed", m.change["legal_position"])

    def test_unrelated_texts_are_uncertain_not_trusted_because_the_table_says_so(self):
        m = sm.cross_check(row("ipc-bns", "379", "Theft", "351", "Criminal intimidation", "same"), getter)
        self.assertEqual(m.relation, "uncertain")

    def test_missing_provision_is_uncertain(self):
        self.assertEqual(sm.cross_check(row("ipc-bns", "999", "x", "303", "Theft", "same"), getter).relation, "uncertain")
        self.assertIn("IPC 999", sm.cross_check(row("ipc-bns", "999", "x", "303", "Theft", "same"), getter).verification["missing_in_corpus"])

    def test_merged_row_with_weak_text_support_is_partial_or_uncertain_never_exact(self):
        m = sm.cross_check(row("ipc-bns", "1", "Short title", "1", "Short title", "merged"), getter)
        self.assertIn(m.relation, ("partial", "uncertain"))

    def test_pairs_keep_the_three_acts_separate(self):
        self.assertEqual({p["new"] for p in sm.PAIRS.values()}, {"BNS", "BNSS", "BSA"})
        self.assertEqual({p["old"] for p in sm.PAIRS.values()}, {"IPC", "CrPC", "IEA"})


class ParsingTests(unittest.TestCase):
    def test_split_sections(self):
        self.assertEqual(sm.split_sections("126, 127"), ["126", "127"])
        self.assertEqual(sm.split_sections("141-143"), ["141", "142", "143"])
        self.assertEqual(sm.split_sections("132(1)&(2), 132(3)"), ["132"])
        self.assertEqual(sm.split_sections("41A"), ["41A"])

    def test_quantities_and_number_words(self):
        self.assertEqual(sm.quantities("imprisonment for three years and fine of 5,000 rupees"), {"3 year", "5000 rupee"})

    def test_canonical_act(self):
        for a, c in (("ipc", "IPC"), ("Indian Penal Code", "IPC"), ("Cr.P.C", "CrPC"), ("bharatiya nagarik suraksha sanhita", "BNSS"),
                     ("Evidence Act", "IEA"), ("BSA", "BSA")):
            self.assertEqual(sm.canonical_act(a), c)


class LookupAndGatingTests(unittest.TestCase):
    def setUp(self):
        rows = [row("ipc-bns", "379", "Punishment for theft", "303", "Theft", "same"),
                row("ipc-bns", "506", "Criminal intimidation", "351", "Criminal intimidation", "same")]
        self.recs = [sm.cross_check(r, getter).__dict__ for r in rows]

    def test_lookup_is_directional_and_act_specific(self):
        self.assertEqual(len(sm.lookup("IPC", "379", self.recs)), 1)
        self.assertEqual(len(sm.lookup("BNS", "303", self.recs)), 1)
        self.assertEqual(sm.lookup("BNS", "379", self.recs), [])        # IPC 379 is not BNS 379
        self.assertEqual(sm.lookup("IPC", "303", self.recs), [])

    def test_describe_states_both_acts_and_never_claims_lawyer_verification(self):
        t = sm.describe(sm.lookup("IPC", "379", self.recs)[0])
        for piece in ("IPC 379", "historical", "BNS 303", "current", "2024-07-01", "not verified by a lawyer"):
            self.assertIn(piece, t)

    def test_only_exact_mappings_clear_the_old_law_gate(self):
        ok, notes = sm.old_law_refs_verified([("IPC", "379")], self.recs)
        self.assertTrue(ok and notes)
        ok, notes = sm.old_law_refs_verified([("IPC", "506")], self.recs)          # penalty changed: not exact
        self.assertFalse(ok)
        ok, notes = sm.old_law_refs_verified([("IPC", "379"), ("IPC", "506")], self.recs)
        self.assertFalse(ok)                                                       # one weak ref keeps the whole answer unverified
        ok, notes = sm.old_law_refs_verified([("IPC", "9999")], self.recs)
        self.assertFalse(ok)
        self.assertIn("none is asserted", notes[0])
        self.assertFalse(sm.old_law_refs_verified([], self.recs)[0])

    def test_build_reads_the_raw_table_and_writes_a_separate_file(self):
        d = Path(tempfile.mkdtemp())
        src = d / "t.csv"
        with open(src, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row("ipc-bns", "1", "", "1", "", "same").keys()))
            w.writeheader()
            w.writerow(row("ipc-bns", "379", "Punishment for theft", "303", "Theft", "same"))
            w.writerow(row("other-pair", "1", "", "1", "", "same"))
        maps = sm.build(getter, src)
        self.assertEqual(len(maps), 1)                                             # unknown pair ignored
        out = sm.write(maps, d / "verified" / "m.jsonl")
        self.assertTrue(out.exists())
        self.assertEqual(src.read_text(encoding="utf-8").count("379"), 1)          # raw table untouched


if __name__ == "__main__":
    unittest.main()


class FocusTests(unittest.TestCase):
    def test_subsection_focus_compares_only_the_cited_subsection(self):
        text = "318. Cheating. (1) Whoever cheats is said to cheat. (2) Whoever cheats shall be punished with three years. (4) Whoever cheats and dishonestly induces delivery shall be punished with seven years. (5) Another rule."
        out = sm.focus(text, "318", "318(4)")
        self.assertIn("dishonestly induces delivery", out)
        self.assertNotIn("Another rule", out)
        self.assertNotIn("said to cheat", out)

    def test_focus_falls_back_to_the_whole_section_when_layout_is_not_recognised(self):
        self.assertEqual(sm.focus("Plain text without markers", "10", "10(3)"), "Plain text without markers")
        self.assertEqual(sm.focus("whole", "10", "10"), "whole")


class AgentIntegrationTests(unittest.TestCase):
    """The mapping drives the compliance decision for questions that name an old Act."""

    def setUp(self):
        sm.reset_cache()
        rows = [row("ipc-bns", "379", "Punishment for theft", "303", "Theft", "same"),
                row("ipc-bns", "506", "Criminal intimidation", "351", "Criminal intimidation", "same")]
        sm._cache = [sm.cross_check(r, getter).__dict__ for r in rows]

    def tearDown(self):
        sm.reset_cache()

    def run_q(self, q):
        from langchain_core.documents import Document
        from app.agents.orchestrator import run_multi_agent
        d = Document(page_content="303. Theft. Whoever commits theft shall be punished with imprisonment of either description for a term which may extend to three years, or with fine.",
                     metadata={"act_name": "The Bharatiya Nyaya Sanhita, 2023", "document_type": "act", "jurisdiction": "Central", "section_no": "303"})

        class R:
            def retrieve(self, q, top_k=4, filters=None):
                return [d]

        def dead(agent, system, user):
            raise ConnectionError("no model")
        return run_multi_agent(q, retriever=R(), llm_fn=dead)

    def test_plan_extracts_old_law_references_with_their_own_act(self):
        from app.agents.llm import RunContext
        from app.agents.research import supervisor_plan
        p = supervisor_plan("What is the punishment for theft under section 379 IPC?", RunContext(), use_llm=False)
        self.assertEqual([(a.lower(), s) for a, s in p["old_law_refs"]], [("indian penal code", "379")])
        p = supervisor_plan("What is the punishment for theft under section 303 BNS?", RunContext(), use_llm=False)
        self.assertEqual(p["old_law_refs"], [])

    def test_exact_cross_checked_mapping_clears_the_review_and_names_both_acts(self):
        r = self.run_q("What is the punishment for theft under section 379 IPC?")
        self.assertEqual(r["status"], "answered")
        notes = " ".join(r["compliance"]["flags"])
        self.assertIn("IPC 379", notes)
        self.assertIn("BNS 303", notes)
        self.assertIn("not verified by a lawyer", notes)

    def test_changed_mapping_keeps_the_human_review(self):
        r = self.run_q("What is the punishment for criminal intimidation under section 506 IPC?")
        self.assertEqual(r["status"], "pending_human_review")

    def test_unmapped_old_law_section_keeps_the_human_review(self):
        r = self.run_q("What is the punishment under section 9999 IPC?")
        self.assertIn(r["status"], ("pending_human_review", "declined"))
