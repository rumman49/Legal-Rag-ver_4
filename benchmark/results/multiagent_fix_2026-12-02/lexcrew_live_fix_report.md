# LexCrew live execution and legal-accuracy fix: report

## 1. Audit (what was already there, what was not)
| Area | Finding | Action |
|---|---|---|
| Live transport | SSE with resume (`Last-Event-ID`/`?after=`), per-run jsonl persistence, replay API already existed (`events.py`, `agents_routes.py`, `runner.py`, `agents.js`). The UI was already live for runs started from the page. | kept |
| Event schema | lacked `agent_name`, `message`, `execution_duration`, `source_count`, `output_reference`, `error_details`; no `model_started` / `model_token` / `retrieval_completed` / `verification_completed`; names `plan_ready`, `review_required` | added fields (old names kept as aliases), added the four event types, renamed to `plan_created`, `human_review_required` |
| Parallelism | the three research agents already run in a thread pool (`max_parallel_research=3`); analysis -> opposing counsel -> citation check -> compliance are true data dependencies | kept; added tests that **measure** overlap and dependency order |
| Model streaming | Ollama called non-streaming, so nothing could be shown while a model generated | streamed; a `model_token` event every 40 tokens (token count only, no model text) |
| UI | no live/replay distinction, no pause of display, no "new run", no per-agent activity (retrieving / generating / verifying), skipped reasons not on the roster, agents could stay "waiting" after a finished run | added (see section 3) |
| Legal checks | claim numbers matched against any number in the text; section/act pairing not checked; repealed colonial codes not recognised (corpus records no status); no completeness check | added (see section 4) |

## 2. Backend changes
`backend/app/agents/events.py` (schema), `llm.py` (streaming, `model_started`/`model_token`), `research.py` (`retrieval_completed`, landmark-case routing, `historical`/`personal_context` flags), `orchestrator.py` (event renames, `verification_completed`, echo filter), `verify.py`, `reasoning.py`, `extractive.py`.

## 3. Frontend changes (`static/lexcrew.html`, `static/lexcrew/agents.js`)
- LIVE / REPLAY · RECORDED / PAUSED badge; replay is visibly different from live.
- **Pause display / Resume display**: events received while paused are buffered and applied on resume; the backend run is untouched.
- **New run** button; existing Replay last run and Recorded runs selector kept.
- Roster shows the real phase from the last event (Retrieving sources, Thinking / generating with token count, Verifying), source count, elapsed time, skip reasons, failure errors, retry reasons.
- Human review shows "Human approval needed"; it is never marked as an AI agent completing a review.
- When a live run ends or a replay finishes, agents that never ran are shown as Skipped ("not reached") instead of Waiting.
- Not tested in a browser by me: the JS passes `node --check` and the server serves it, but I did not click through the UI.

## 4. Legal-accuracy changes
- Durations in a claim ("seven years") must appear as durations in the cited text; a bare "7" elsewhere no longer supports them.
- A provision named with its act ("section 406 BNS") must exist in that act's evidence (or be quoted inside it): an IPC section can no longer pass as a BNS section.
- IPC / CrPC / Evidence Act evidence is flagged as replaced on 1 July 2024 and sent to human review unless the question is historical.
- Completeness notes: punishment asked but not verified; judgments asked but none verified; rules asked but none; a named landmark case that was not itself retrieved.
- Claims that only restate the question are rejected; extractive fallback prefers punishment sentences and skips illustrations.
- Opposing counsel: repeated objections count once; a "not supported by the evidence" objection against a claim the deterministic checker verified is recorded as a flag, not a review trigger. Objections about exceptions/conflicts still force review.

## 5. Tests actually run
`python -m unittest backend.tests.test_live_execution_and_legal backend.tests.test_verifier_regressions backend.tests.test_agents backend.tests.test_agent_events` -> **93 tests, OK** (24 new in `test_live_execution_and_legal.py`).
They check: measured concurrency of the three research agents; dependency order; events visible while the run is still alive; event schema; skip reasons and no agent left waiting; failed-agent `error_details`; retry event with reason; replay equals the original after a simulated restart; reconnect returns the missed events without duplicates; human review as `awaiting_review` not a completion; theft 3 vs 7 years; IPC 406 vs BNS; repealed-IPC private defence; missing-judgment and missing-punishment disclosure; the ten topics are routed and not blocked.

## 6. Real end-to-end runs (live server, qwen2.5:3b, 10 questions; `live_topics.py`)
Run 1 (before the quality fixes) vs run 2 (after):

| Topic | Run 1 | Run 2 | Note on run 2 |
|---|---|---|---|
| BNS theft | completed | completed | punishment sentence now returned (3 years + repeat-offender clause); run 1 returned an illustration |
| Puttaswamy | held | completed | retrieved Puttaswamy paragraphs, but the first claim is about the Aadhaar challenge, not privacy: **weak answer**, only flagged by opposing counsel |
| Article 19 speech | completed | completed | no Supreme Court judgment retrieved; this is disclosed, not hidden |
| Bank fraud / CBT | held | completed | short answer, defines CBT only |
| PMLA | completed | completed | does not connect CBT as a predicate offence |
| Private defence | completed | completed | BNS s.38 answer |
| False arrest + bribery | declined | declined | **retrieval gap**; decline text was in Hinglish for an English question (language detection) |
| D.K. Basu | held | completed | judgment itself not retrieved; disclosed |
| Arnesh Kumar | held | completed | judgment itself not retrieved; disclosed |
| Personal liberty | completed | completed | duplicate claim from two Constitution documents |

Latency in run 2 was higher (up to 152 s) than in run 1 for the same questions; the machine was under memory pressure. These runs are a smoke test, not a scored benchmark: there is no gold answer set for these ten, and I did not score them.

## 7. Limitations (not done)
- COUNTERPOINT (opposing counsel) still runs after the analysis; it does not run concurrently with it (it needs the draft claims). No change to agent topology.
- No ratio vs obiter classification: the corpus tags judgment parts (facts / submissions / analysis / conclusion) and only those are used.
- The three retrieval gaps above (Article 19 judgments, D.K. Basu / Arnesh Kumar judgments, false-arrest remedies) are corpus/retrieval problems I did not fix.
- Zero of the ten answers were held for human review in run 2 (five in run 1). That follows from the objection rules above; it is a policy choice to review rather than silently accept, and you may want a stricter setting.
- `answer_bench` was not re-run after these latest changes (only the 40-question run from the earlier task exists); the 85-question evaluation was not run.
- Git: all agent code, tests and the 3D room are untracked files in this branch, so there is no meaningful `git diff` for them. Nothing was committed or pushed.
