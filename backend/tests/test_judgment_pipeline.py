"""Tests for judgment ingestion improvements (older JUDIS-format and unnumbered judgments). Deterministic, no models.
Run: .venv\\Scripts\\python.exe -m unittest backend.tests.test_judgment_pipeline -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.corpus_build.metadata import judgment_fields  # noqa: E402
from app.corpus_build.segmenter import _sentence_blocks, segment_judgment  # noqa: E402

JUDIS = """http://JUDIS.NIC.IN SUPREME COURT OF INDIA Page 1 of 9
PETITIONER:
ALPHA SHARMA
Vs.
RESPONDENT:
STATE OF EXAMPLE
DATE OF JUDGMENT: 18/12/1996
BENCH: KULDIP SINGH, A.S. ANAND
CITATION: 1997 AIR 610 1997 SCC (1) 416
JUDGMENT:
J U D G M E N T
DR. ANAND, J.
"""
SENT = "The court considered the submission carefully and found that the procedure was not followed in this case. "


class MetadataTests(unittest.TestCase):
    def test_judis_header_gives_title_court_bench_citation_date(self):
        f = judgment_fields(JUDIS + SENT * 20)
        self.assertEqual(f["case_title"], "ALPHA SHARMA v. STATE OF EXAMPLE")
        self.assertEqual(f["court"], "Supreme Court of India")
        self.assertEqual(f["decision_date"], "1996-12-18")
        self.assertIn("KULDIP SINGH", f["judges"])
        self.assertIn("1997 AIR 610", f["citation"])

    def test_signature_line_date_when_no_label(self):
        text = "IN THE SUPREME COURT OF INDIA\nA v. B\n" + SENT * 30 + "\nNEW DELHI; NOVEMBER 12, 2013.\n"
        self.assertEqual(judgment_fields(text)["decision_date"], "2013-11-12")

    def test_given_values_still_win(self):
        f = judgment_fields(JUDIS + SENT * 20, {"case_title": "Given Title", "decision_date": "2000-01-01"})
        self.assertEqual((f["case_title"], f["decision_date"]), ("Given Title", "2000-01-01"))


class SegmentationTests(unittest.TestCase):
    def test_unnumbered_long_judgment_is_not_one_giant_header(self):
        body = "JUDGMENT:\n" + (SENT * 400).replace(". ", ".\n", 0)         # ~40k chars, no blank lines, no numbered paragraphs
        text = "PETITIONER: A Vs. RESPONDENT: B DATE OF JUDGMENT: 01/01/1980\n" + SENT * 40 + "\n\n" + body
        provs = segment_judgment(text)
        self.assertLess(max(len(p.text) for p in provs), 5000)      # no 40k-char blob (the pre-judgment headnote block may be a few k)
        self.assertGreater(len(provs), 10)
        headers = [p for p in provs if p.kind == "header"]
        self.assertTrue(all(len(h.text) < 2500 for h in headers))

    def test_machine_segments_are_not_given_court_paragraph_numbers(self):
        text = "JUDGMENT:\n" + SENT * 300
        nums = [p.number for p in segment_judgment(text) if p.kind == "para"]
        self.assertTrue(nums and all(str(n).startswith("S") for n in nums), nums[:5])

    def test_numbered_modern_judgment_keeps_its_own_paragraph_numbers(self):
        text = "REPORTABLE\nA v. B\nJUDGMENT\n" + "".join(f"{i}. {SENT * 3}\n" for i in range(1, 8))
        nums = [p.number for p in segment_judgment(text) if p.kind == "para"]
        self.assertEqual(nums, [str(i) for i in range(1, 8)])

    def test_sentence_blocks_cover_the_text_without_loss(self):
        t = SENT * 100
        blocks = _sentence_blocks(t, 1200)
        self.assertEqual(" ".join(" ".join(blocks).split()), " ".join(t.split()))
        self.assertTrue(all(len(b) <= 1900 for b in blocks))


if __name__ == "__main__":
    unittest.main()
