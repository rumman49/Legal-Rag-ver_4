"""Targeted checks for the collection classifier and the acquisition hub (no network, no Chroma writes)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="acq_test_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.acquisition import fetcher, pipeline                      # noqa: E402
from app.acquisition.fetcher import FetchRefused                    # noqa: E402
from app.acquisition.sources import Source, get_source, save_source  # noqa: E402
from app.rag import collections as C                               # noqa: E402


class ClassifyTests(unittest.TestCase):
    def test_types(self):
        self.assertEqual(C.classify({"document_type": "act", "act_title": "The Bharatiya Nyaya Sanhita, 2023"})[0], C.LEGISLATION)
        self.assertEqual(C.classify({"document_type": "notification", "act_title": "X"})[0], C.REGULATIONS)
        self.assertEqual(C.classify({"document_type": "judgment", "act_title": "A v. B"})[0], C.JUDGMENTS)
        self.assertEqual(C.classify({"document_type": "act", "act_title": "Delhi Shops Rules, 1995"})[0], C.REGULATIONS)
        # old primary legislation named "Regulation" with "Act" elsewhere stays legislation
        self.assertEqual(C.classify({"document_type": "act", "act_title": "Bengal Regulation XX of 1810"})[0], C.LEGISLATION)
        self.assertEqual(C.classify({"document_type": "weird", "act_title": "Something"})[0], C.OTHER)
        self.assertEqual(C.classify({"document_type": "act", "act_title": ""})[0], C.OTHER)


class FetcherTests(unittest.TestCase):
    def src(self, **kw):
        return Source(id="t", name="t", allowed_hosts=["example.org"], enabled=True, **kw)

    def test_disabled(self):
        with self.assertRaises(FetchRefused):
            fetcher.fetch("https://example.org/a.pdf", Source(id="t", name="t", allowed_hosts=["example.org"]))

    def test_host_not_allowed_and_scheme(self):
        with self.assertRaises(FetchRefused):
            fetcher.fetch("https://evil.example.com/a.pdf", self.src())
        with self.assertRaises(FetchRefused):
            fetcher.fetch("file:///etc/passwd", self.src())

    def test_private_address_refused(self):
        s = Source(id="t", name="t", allowed_hosts=["localhost"], enabled=True)
        with self.assertRaises(FetchRefused):
            fetcher.fetch("http://localhost/x.pdf", s)

    def test_no_allowlist_refused(self):
        with self.assertRaises(FetchRefused):
            fetcher._check_url("https://example.org/a", Source(id="t", name="t"))

    def test_restricted_source_cannot_use_automation(self):
        with self.assertRaises(ValueError):
            save_source(Source(id="r", name="r", access="restricted", method="crawl4ai"))

    def test_captcha_regex(self):
        self.assertTrue(fetcher.CAPTCHA_RE.search("<div class='g-recaptcha'>"))


class PipelineTests(unittest.TestCase):
    def test_default_catalogue(self):
        self.assertEqual(get_source("indian_kanoon").access, "paid")
        self.assertFalse(get_source("india_code").enabled)             # nothing runs until an admin enables it
        self.assertEqual(get_source("high_courts").access, "restricted")

    def test_duplicate_detected_by_checksum(self):
        src = Source(id="india_code", name="IC", allowed_hosts=["x"], enabled=True)
        pipeline._record({"id": "old1", "source_id": "india_code", "url": "u", "status": "ingested",
                          "checksum": __import__("hashlib").sha256(b"same").hexdigest(), "title": "T", "document_type": "act"})
        r = pipeline.ingest_content(src, "u2", b"same", "text/plain")
        self.assertEqual(r["status"], "duplicate")
        self.assertEqual(r["duplicate_of"], "old1")

    def test_version_detection(self):
        prior = pipeline._record({"id": "v1", "source_id": "s", "url": "https://x/a.pdf", "status": "ingested", "checksum": "aaa",
                                  "title": "The Test Act, 2020", "doc_key": pipeline._norm_title("The Test Act, 2020"),
                                  "document_type": "act", "version": 1, "chunk_ids": ["c1"]})
        found = pipeline._prior_versions("https://x/a.pdf", "whatever", "act", "bbb")
        self.assertIn("v1", [p["id"] for p in found])
        found = pipeline._prior_versions("https://other", "THE TEST ACT 2020", "act", "bbb")
        self.assertIn("v1", [p["id"] for p in found])
        self.assertEqual(pipeline._prior_versions("https://x/a.pdf", "x", "act", "aaa"), [])   # same checksum: not a new version
        self.assertTrue(prior)

    def test_blocked_is_recorded_not_raised(self):
        src = Source(id="india_code", name="IC", allowed_hosts=["example.org"], enabled=True)
        with mock.patch.object(pipeline, "get_source", return_value=src), \
             mock.patch.object(fetcher, "fetch", side_effect=FetchRefused("blocked_human_required: CAPTCHA")):
            out = pipeline.acquire_urls("india_code", ["https://example.org/doc.pdf"])
        self.assertEqual(out[0]["status"], "blocked")
        self.assertIn("CAPTCHA", out[0]["error"])


if __name__ == "__main__":
    unittest.main()


class FakeCol:
    def __init__(self, rows):
        self.rows = rows            # (id, dist)

    def query(self, query_embeddings, n_results, include):
        r = sorted(self.rows, key=lambda x: x[1])[:n_results]
        return {"ids": [[i for i, _ in r]], "documents": [[""] * len(r)], "metadatas": [[{}] * len(r)],
                "distances": [[d for _, d in r]]}


class SplitRoutingTests(unittest.TestCase):
    def setUp(self):
        from app.rag.corpus_store import CorpusStore
        self.q = CorpusStore._query_rows
        self.cols = {C.LEGISLATION: FakeCol([("L1", 0.3), ("L2", 0.5), ("L3", 0.6), ("L4", 0.7)]),
                     C.JUDGMENTS: FakeCol([("J1", 0.2)])}
        self.orig = FakeCol([("L1", 0.3), ("J1", 0.2), ("R1", 0.1)])

    def run_q(self, prefs, ready=True, n=8):
        with mock.patch.object(C, "split_ready", return_value=ready), \
             mock.patch.object(C, "get_collection", side_effect=lambda n: self.cols[n]):
            return [r[0] for r in self.q(self.orig, [0.0], n, prefs)]

    def test_no_preference_uses_original(self):
        self.assertEqual(self.run_q(()), ["R1", "J1", "L1"])

    def test_preferred_collection_only_when_enough_hits(self):
        self.assertEqual(self.run_q((C.LEGISLATION,), n=8), ["L1", "L2", "L3", "L4"])

    def test_fallback_to_original_when_preferred_is_thin(self):
        out = self.run_q((C.JUDGMENTS,), n=8)            # 1 hit < max(3, 2): falls back, keeps J1 once
        self.assertEqual(out, ["R1", "J1", "L1"])

    def test_split_not_ready_ignores_preference(self):
        self.assertEqual(self.run_q((C.LEGISLATION,), ready=False), ["R1", "J1", "L1"])
