# Multi-agent workflow audit

Code audited: `backend/app/agents/` (`orchestrator.py`, `research.py`, `evidence.py`, `reasoning.py`, `verify.py`, `llm.py`, `schemas.py`, `registry.py`, `review.py`). Live agent configuration (read from a copy of `data/agents/state.json`): shared model `qwen2.5:7b`, `num_ctx` 4096, one revision cycle, `max_tokens` 700 (analysis) / 500 (opposing counsel) / 300 (supervisor).

Two kinds of evidence are used and kept apart:
1. **Isolated harness** (`scripts/agent_oracle_harness.py`, results in `agent_oracle_results.json`). No corpus load, no Chroma, no live server, no Ollama. Retrieval is replaced by an *oracle*: the real indexed chunks of the gold provisions/judgments, merged by the real `CorpusStore.merged()`. The LLM is a recorder that returns scripted, faithful claims and logs the exact prompt each agent receives. Anything lost or accepted here is therefore caused by the agent plumbing, not by retrieval or model quality. Agent state was written to a scratch directory.
2. **Live runs** through `/api/agents/ask` (section 4 and `end_to_end_results.json`).

## 1. Per-agent findings

| Agent | Input | Output | Right evidence? | Source refs kept? | Unsupported claims? | Information discarded? | Duplicated work? | Schema validated? | Failure handled? |
|---|---|---|---|---|---|---|---|---|---|
| **Supervisor** (`research.supervisor_plan`) | question | plan: agents, sub-questions, flags (`exact_ref`, `old_law`, `wants_case_law`, ...) | regex routing; LLM call only for a complex question with no named act (`not plan["exact_ref"]`) | n/a | no | A multi-part question that names a section ("Is a wife entitled under section 125 CrPC and what did the Supreme Court say?") is never decomposed | no | `PlanOutput` | LLM failure falls back to the deterministic plan |
| **Legislation / Rules / Case-law research** (no LLM) | question + type filters | `retriever.retrieve(top_k=4)` documents, kept only if their kind matches the agent | strict type filters, split collections | `EvidenceItem` keeps title, provision, court, date, citation, judgment part, score | no (no generation) | `meta` keeps only 10 keys; `heading_context`, `doc_id`, `para_range`, `case_number`, page fields are dropped; see 2.4 | each agent re-runs the whole hybrid retrieval (query embedding, BM25, two rerankers): up to 3 agents x 3 sub-questions = 9 retrievals | n/a | exception caught per job; if every agent fails, the run is declined with the "not found" text (indistinguishable from "no law on this") |
| **Legal Analysis** (LLM) | question + `store.top(4)` evidence | claims `{text, evidence_ids, quote}` + caveats | **only 4 items, legislation first**; see 2.1 | ids carried through | model may; the checker filters (section 3) | prompt shows 1,200 chars per item when 4 items, silently cut, no marker; caveats never reach the user | repeats work in the revision pass | `AnalysisOutput`, 1 retry; invalid output returns an explicit "no answer" | yes (`analysis agent failed`) |
| **Opposing Counsel** (LLM) | same 4 items + draft claims | up to 6 objections `{issue, severity, evidence_ids}` | same truncated 4 items | ids validated against the store | objection text is unverified free text | n/a | partly duplicates the analysis agent's reading | `OpposingOutput` | skipped for exact lookups, empty on failure |
| **Citation Checker** (deterministic) | claims + **full** evidence | verified / rejected claims with reasons | uses the full text, not the truncated prompt text | yes | see 3 | n/a | no | n/a | n/a |
| **Compliance** (deterministic) | plan, verified, rejected, objections, status | risk, flags, notes, `requires_human_review`, decline | n/a | n/a | no | medium objections stay in `flags` (not shown to the user) | no | n/a | n/a |
| **Explainer** (LLM, only if language is not English or `explain=true`) | verified answer | plain-language rendering | n/a | keeps `[E#]` | rejected if it adds numbers or tags | n/a | n/a | `ExplainerOutput` plus number/tag subset check | fails closed (verified answer shown unchanged) |
| **Human review** | held draft | review task, never auto-closed | n/a | evidence snapshot without `meta` | n/a | n/a | n/a | `ReviewTask` | n/a |

Good design choices confirmed in the code and by the harness: the user-facing answer is composed **only from verified claims plus deterministic notes** (`compose_answer`), never from free model text; unverified model caveats are returned separately (`unverified_model_notes`); an injected document cannot approve itself (the review queue accepts only an authenticated human call); evidence text is delimited as data in the prompt; an agent can only use tools on its registry list.

## 2. Evidence loss between agents (measured)

### 2.1 Judgments never reach the analysis or opposing-counsel prompt when there are four or more statutes
`EvidenceStore.top(4)` sorts by kind (legislation, rule, judgment) and keeps four (`PROMPT_ITEMS = 4`, `reasoning.py:13`; `evidence.py:top`). Both `run_analysis` and `run_opposing` use it. The legislation agent returns up to `top_k=4` plus up to 2 cross-references added after `top_k` (`hybrid_retriever._add_cross_references`), so four or more legislation items is the normal case.

Harness scenario S4 (`CrPC s.125` + three more provisions as legislation evidence, two real Rajnesh v. Neha chunks as judgment evidence, 6 evidence items): the analysis prompt contained E1 to E4 (all legislation) and **not E5 or E6 (the judgments)**. The final answer would have no case law, and nothing in the output says that retrieved case law was dropped (`gaps` is only filled when no judgment was found at all). Severity: **high** for any "law + case law" question.

### 2.2 Silent truncation in the agent prompt
`format_for_prompt` allots `max(1000, 4800 // n_items)` characters per item and cuts with `body[:chars]` (no ellipsis, mid-word). Measured on real provisions (`agent_oracle_results.json`):

| Scenario | Item | Full text | Shown to the analyst |
|---|---|---:|---:|
| S4, 4 items | CrPC s.125 | 3,391 | 1,200 (35%) |
| S4, 4 items | BNSS s.144 | 4,153 | 1,200 (29%) |
| S4, 4 items | CrPC s.126 | 3,429 | 1,200 (35%) |
| S2, 1 item | BNS s.101 (murder) | 5,291 | 4,800 (91%): `Exception 1` present, **`Exception 5` cut off** |
| S1, 1 item | NI Act s.138 | 1,950 | 1,950 (100%): proviso and Explanation present |
| S5, 1 item | RTI s.8 | 3,630 | 3,630 (100%) |

The budget is inverse to item count, so a question that retrieves several provisions (the case where exceptions matter most) gives each the smallest window. The model is not told text was cut.

### 2.3 Revision can silently discard verified claims
The revision is kept if it has at least one verified claim and no more rejected claims than the draft (`orchestrator.py`: `len(bad1) <= len(bad0) and ok1`). Harness scenario S6: draft of 3 claims, all verified (BNS 103 twice, BNS 104); opposing counsel raised one *medium* objection; the scripted revision returned 1 claim. Trace: `legal_analysis revised verified=1 rejected=0`. The **final answer kept one of the three verified claims and dropped the section 104 content**; the objection only appears in `compliance.flags`, not in the answer. The rule should compare the *amount of verified support*, not only the count of rejected claims.

### 2.4 Source references are dropped at the API boundary
`_ev_dict` excludes `meta` and `_citation` is built from the `EvidenceItem` fields. The returned evidence and citations therefore contain no `source_url`, `doc_id` or `chunk_id`, although the evidence item had them. Review tasks store the same stripped evidence. A reviewer cannot open the source document from the review queue; they get the title, provision and a 500-character snippet. Judgment paragraph ranges survive only through `provision_label` (`Para 195-196`) when `para_range` was present. Severity: medium.

### 2.5 Compliance and objections
Medium-severity objections go to `flags`, which are not part of the user-visible answer; only deterministic notes (`answer_notes`: rejected-claim count, repealed status, amendments, conflicts, gaps) reach the user. High-severity objections force human review. Objection text is never verified against the evidence beyond its ids, yet the revision step feeds that text to the analyst with the instruction to "remove or correct claims" (`reasoning.run_analysis`): an invented objection can remove a true claim, and as shown in 2.3 the removal is accepted.

## 3. Citation Checker: what it does and does not catch

Ten probes against real evidence (NI Act s.138, BNS s.103, real judgment chunks), `agent_oracle_results.json -> citation_checker_probes`. The first four columns are the probe, the checker's verdict, the right verdict and whether the checker was right.

| Probe | Accepted? | Should be | Checker correct |
|---|---|---|---|
| P1 faithful claim with a verbatim quote | yes | yes | yes |
| P2 **negation inverted** ("not punishable with imprisonment"), real quote attached | yes | no | **no** |
| P3 **wrong number that exists elsewhere in the text** ("imprisonment up to fifteen years"; "fifteen days" is in the text) | yes | no | **no** |
| P4 **qualification dropped** ("applies whenever a cheque is returned unpaid"), omitting the proviso | yes | no | **no** |
| P5 non-existent section 999 | no | no | yes |
| P6 quote taken from a different evidence item than the one cited | no | no | yes |
| P7 holding attributed to the court, cited only to counsel's submissions | no | no | yes |
| P8 same holding, cited to the submissions chunk **plus an unrelated `analysis` chunk** | yes | no | **no** |
| P9 NI Act text attributed to the Bharatiya Nyaya Sanhita | no | no | yes |
| P10 **parties swapped** (the payee commits the offence) | yes | no | **no** |

5 of 10 correct; all 5 errors are false accepts. The checker is a sound **fabrication** filter (invented sections, acts, quotes, numbers absent from the evidence, counsel-only "holdings") but not a **meaning** filter. It validates that the quote is in the cited text and that numbers, section references and act names occur somewhere in the cited items, then requires 50% content-word overlap. It never relates the claim's polarity or role structure to the quote. Because the user-visible answer is built from `claim.text`, a fluent wrong claim with a real quote passes into the answer. Probe set is small and hand-written; it demonstrates failure classes, not a rate.

Judgment part rule (`verify.check_claim`, step 5): it relies on `judgment_role`, whose labels are unreliable (`chunking_audit.md`, section 5: 3 of 16 sampled `conclusion` chunks were operative conclusions; 4 of 10 sampled `submissions` chunks were not counsel's argument), and is bypassed by co-citing any `analysis` item (P8).

## 4. Live multi-agent runs

Seven questions through the live `/api/agents/ask` (`e2e_http_raw.json`, summarised with manual verdicts in `end_to_end_results.json`). qwen2.5:7b, GPU shared with another session's benchmark.

| Q | Status | LLM calls | Latency | Retrieved evidence | Verified / rejected claims | Verdict |
|---|---|---:|---:|---|---|---|
| E1 s.138 NI Act | answered | 1 | 24.6 s | 1 provision | 1 / 0 | correct but incomplete (2-year term only; no fine, no proviso) |
| E2 BNS 103 and 104 | answered | 1 | 51.9 s | 2 provisions | 3 / 0 | correct |
| E3 Rajnesh v. Neha | answered | 3 | 175.3 s | 6 judgment chunks (5 of the case, 1 other case) | 1 / 0, 2 objections (medium, low) | the "held within 60 days" claim restates a statutory proviso quoted in the headnote as if it were the Court's holding; the checker accepts a headnote as a source for "held" |
| E4 s.125 CrPC + Supreme Court | pending human review (`rv-a882c570`) | 1 | 48.9 s | **4 copies of s.125, 0 judgments** | 1 / 0 | claim "s.125 does not explicitly mention wives" is false and verified |
| E5 exceptions to murder (BNS) | answered | 3 | 52.0 s | s.105, 101, 110, 103 | 1 / 0, 1 medium objection | wrong provision described (s.105); the Exceptions were never in the prompt |
| E6 crypto tax 2030 | declined | 0 | 8.5 s | none | - | correct decline |
| E7 section 999 BNS | declined | 0 | 0.07 s | none | - | correct decline |

Observations:
- Opposing counsel ran on E3 and E5 and was right to object (E5: "overstates the evidence"), but the answer was still released with the claim intact because a medium objection only adds a flag.
- The final answers are one to three bullet claims. Compared with the baseline answers on the same questions, the agent answers are shorter, always traceable to a quote, and omit most qualifications. Where retrieval is right (E1, E2) both paths are right; where retrieval is wrong (E4, E5) both are wrong, and the extra agents add 2 to 4 times the latency without correcting it. **The agents cannot repair a retrieval error: they only filter fabrication.**
- E3 shows evidence loss in the other direction: the evidence store held 6 judgment items but the prompt receives 4 (E5 and E6, including the case's `conclusion` chunk, were cut), because judgments are appended after any legislation and `top(4)` keeps four.
- The `legislation_research` agent ran for E3 (a case question that mentions no statute) and returned nothing; only the case-law agent contributed. Harmless but costs a full retrieval.

## 5. Verdicts

- **Does the Analysis agent receive the full relevant research evidence?** No. It receives at most 4 items (legislation first) and between 29% and 91% of each item's text in the measured cases. Judgments are dropped whenever four or more statutes exist.
- **Does Opposing Counsel distinguish counterarguments from established facts?** Structurally yes (its output never enters the answer text and is tagged by severity), but it reads the same truncated evidence, its objection text is unverified, and the revision path lets it delete verified content.
- **Does the Citation Checker validate the actual supporting text?** It validates that the quoted words exist in the full cited text and that numbers, provisions and act names exist in it. It does not validate that the claim means what the quote means (probes P2, P3, P4, P8, P10).
- **Are judgment holdings kept apart from counsel submissions, facts and observations?** The design intends it (prompt labels, verifier rule). The input labels are noisy and the rule is bypassable.
- **Is a failure handled safely?** Mostly yes: no LLM output reaches the user unverified, an unavailable model produces an explicit "no answer" with the evidence listed, review tasks are never auto-closed. Weak spot: a research failure is reported as "not found in my legal database".
