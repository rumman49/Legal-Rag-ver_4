# Regression test results

Command: `.venv\Scripts\python.exe -m unittest backend.tests.test_verifier_regressions backend.tests.test_agents backend.tests.test_agent_events`
Result: **69 tests, OK** (raw output: `unittest_output.txt`). 30 are new (`backend/tests/test_verifier_regressions.py`).

Coverage: supported claim, paraphrase, number-word equivalence, unsupported number, wrong section, wrong act, unrelated wording,
negation -> needs_check, pooled multi-chunk support, wrong judgment date, counsel submission vs court conclusion, metadata
date claim, extractive claims verbatim, submissions never extracted, model-down fallback, baseline-retrieval retry, empty
retrieval declines, out-of-scope questions (7 foreign/prediction/evasion) with zero LLM calls, Indian questions not gated,
personal context vs personal advice, historical flag, human-review triggers (repealed vs historical, old-law mapping,
objection tied/untied to used evidence, objection to an already-rejected claim, amendment note alone, rejected-share).

Six existing tests were updated because the behaviour changed on purpose (declined -> answered via extractive fallback when the
model's claim fails; model-down answers from quoted evidence; fabricated quote no longer rejects a claim that is supported
by its text; personal-context no longer reviewed; fixture for "index offline"). Per-benchmark-failure coverage: the judgment-date,
lay/personal, held-by-stale-objection, and punishment-hold patterns are each covered by one test; individual benchmark
questions are not hard-coded as tests (they need the live corpus). Conflicting-source detection has only the pre-existing test.
