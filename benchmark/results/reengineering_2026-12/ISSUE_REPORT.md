# LexCrew multi-agent architecture: issue report and implementation plan

Status: report written BEFORE any reengineering change. Evidence is from (a) the code, (b) `data/agents/logs.jsonl` (75 real runs, 524 log rows),
(c) saved benchmark rows (`heldout_*.json`, `ablation_ablation.partial.json`, `live_topics_run2.json`), (d) earlier fix reports.
No claim below is from memory.

## 0. The nine agents as they exist in the code
| Brief | Code id | What it really is |
|---|---|---|
| Nexus | `supervisor` | deterministic regex routing; ONE LLM call only for complex or situation-style questions (issue spotting) |
| LexScan | `legislation_research` | no LLM; the shared hybrid retriever with Act-type filters |
| (RuleTrace) | `rules_research` | no LLM; same retriever, rule/regulation filters. Not in the brief's list |
| CaseTrace | `case_law_research` | no LLM; same retriever, judgment filter |
| Insight | `legal_analysis` | LLM; drafts claims as JSON |
| Counterpoint | `opposing_counsel` | LLM; objections as JSON |
| CiteProof | `citation_checker` | deterministic Python (not an LLM) |
| RiskShield | `compliance` | deterministic Python; also holds the completeness checks |
| "Outline" | `explainer` | LLM; only a plain-language rewrite for non-English or "explain" requests |
| "Scribe" | does not exist | the English answer is built by `compose_answer` (deterministic, from verified claims). The brief's "Scribe must not alter conclusions" is already true by construction |
Consequence: only 3 of the 9 call a model on every run (Nexus sometimes, Insight, Counterpoint sometimes). The retrieval work is done by one retriever behind three names.

## 1. Measured facts
- 75 runs; model-call rows per run: mean 2.59, max 6.
- Insight (legal_analysis): 66 ok, **18 ReadTimeout (150 s each; median failed call 152 s vs 8.4 s for a good one)**. Two attempts per call means a stalled model costs up to ~300 s before the extractive fallback starts.
- Counterpoint: 29 ok, 12 skipped, 2 errors (1 timeout, 1 invalid JSON).
- Revision loop (second Insight call): started in 24 of 75 runs, kept 23, discarded 1.
- Invalid-JSON failures: 2 of about 140 model calls (1.4%): one Counterpoint, one Nexus. Not a major problem.
- Research errors: 3 x `NameError: filters` (a past code bug, fixed since), 2 x `OSError: paging file too small` (RAM exhaustion).
- CiteProof: 73 claims verified, 9 rejected (11%); 5 runs fell back to extractive claims.
- RiskShield: 10 of 42 runs sent to human review (24%); in the held-out run 12 of 13 review reasons were Counterpoint objections.
- Held-out 40 (qwen2.5:3b): baseline 37/40, agents 32 -> 33 -> 36 (the last after a rule designed on that set; not independent).

## 2. Issues
| # | Sev | Issue | Evidence | Root cause | Files | Fix |
|---|---|---|---|---|---|---|
| 1 | High | Duplicate research | LexScan and RuleTrace run the same query through the same retriever (embed + BM25 + rerank twice); `baseline_fallback` runs it a third time; issue spotting multiplies queries | agents are filter wrappers, not independent sources | research.py | share retrieval per (query) and fan out by type; ablation will say which agents earn their cost |
| 2 | High | Routing misses | a situation question ("arrested, asked for a bribe") planned `legislation_research` only and was declined; routing is regex lists | `TOPIC_WORDS`, `SCENARIO`, `LANDMARK` regexes; no per-question evidence need estimate | research.py | Nexus plan object with required evidence kinds, budget and explicit reasons; scenario questions get issue-spotting AND a case-law lookup when liberty/rights are involved |
| 3 | High | Evidence lost between agents | analysis saw 23-45% of judgments (prefix truncation, since mitigated); only top 4 items reach the prompt (PMLA run: 6 evidence, 4 shown); `citations.text` capped at 6000 chars | prompt budget, `top(4)` | evidence.py, reasoning.py | evidence packet with stable ids passed whole to deterministic stages; model sees ranked, relevance-compressed items; deterministic stages see everything |
| 4 | High | Verified-but-irrelevant claims | Puttaswamy run: first claim (about the Aadhaar challenge) passed CiteProof because the text supports it, though it does not answer the question | CiteProof checks support, not relevance to the question | verify.py | relevance gate: claim must share question terms or the evidence's own heading/ratio must; otherwise `needs_check` |
| 5 | High | Citation validation is about wording, not identity | "Arnesh Kumar observed ..." was verified against a *different* judgment that quotes it | no check that a case name in a claim is the cited judgment's title | verify.py | case-name attribution check (like the Act/section check) |
| 6 | High | Counterpoint contradicts the verifier without evidence | 12/13 review reasons were objections the verifier had already supported; objection schema has no quote | objections need only `issue` text | reasoning.py, schemas.py, registry.py | objections must carry a verbatim quote from cited evidence (deterministically matched), otherwise they cannot hold an answer |
| 7 | Med | Revision loop cost | 24/75 runs paid a second Insight call; 23 kept | triggered by any medium/high objection | orchestrator.py | trigger only on corroborated objections; ablation measures value |
| 8 | High | Unnecessary latency from timeouts | 18 timeouts x 150 s, two attempts | `timeout_s=150`, `retries=1`, no run deadline | llm.py, registry | per-run call budget and deadline (Nexus); one retry only on invalid JSON, none on timeout |
| 9 | Med | Wrong human-review / decline decisions | held-out: 5 of 7 failures were holds; extractive fallback once quoted an illustration instead of the punishment | policy design | reasoning.py, extractive.py | (partly fixed) calibrate: hold only on deterministic signals; extractive prefers operative sentences |
| 10 | Info | Final writer cannot change conclusions | `compose_answer` is deterministic; Outline only translates and its numbers are checked | by design | reasoning.py | keep; add final integrity validator (issue 13) |
| 11 | Low | Invalid JSON | 1.4% of calls; bounded retry exists | model | llm.py | keep; add schema-level coercion (e.g. string -> list) before failing |
| 12 | Med | Error handling | RAM exhaustion kills research silently into a decline; no explicit "agent failed" propagation into compliance | `run_research` swallows exceptions as zero docs | research.py, orchestrator.py | record agent failures in the evidence packet; compliance flags "research incomplete"; decline reason says so |
| 13 | High | No final integrity check | nothing asserts that every `[E#]` in the answer is a verified claim's evidence | answer text built from claims but never re-validated | orchestrator.py, new validator | deterministic final validation: tags, Act/section, current vs repealed, unsupported assertions, review conditions |
| 14 | High | Claims lack provenance fields | `Claim` has text, evidence ids, quote only; evidence has no document id, page, version/date | schema | schemas.py, evidence.py | claim id, source doc id, page range, source version/date, confidence, verification status; ids never change |
| 15 | Med | Brief/code mismatch | no Outline completeness agent, no Scribe | naming | docs | document; completeness stays inside RiskShield |

## 3. Implementation plan (after this report)
1. Structured packet (issue 14, 3, 12): claim/evidence schema with provenance, ids preserved, failures recorded.
2. Nexus plan with budget and deadline (2, 8, 7).
3. CiteProof: relevance gate, case-name identity (4, 5).
4. Counterpoint: quote-backed objections only (6).
5. Final validator (13) and review-condition tests (9).
6. Tests for every item, including invalid JSON, timeouts, repealed and historical sources, conflicting authorities.
7. Ablation (running now: full, no_counterpoint, no_redundant_research, no_revision, lean) decides which agents stay.
8. Blind benchmark: >= 100 questions, mechanical gold wherever the corpus can supply it, author-written items marked unreviewed; frozen and hashed BEFORE the final system is evaluated; evaluated ONCE; no prompt or rule change afterwards that is reported on the same set. Development uses the existing 85 + 40 questions.
9. Report whether 90% was reached, with confidence intervals and every failure.

## 4. Constraints stated up front
- "Independently reviewed gold" is not achievable by me alone. Mechanical gold (statute text, judgment metadata, the cross-checked mapping) is independent of the system; scenario, personal-law and reasoning items will be author-written and labelled unreviewed unless a lawyer reviews them.
- A 90% result on a 100-question set has a wide confidence interval (about +/-6 points at 90%): the report will show it.
- The one-shared-model architecture is kept; the ablation and the model comparison inform, not replace, that decision.
