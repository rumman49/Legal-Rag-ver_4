# Findings and recommendations

Nothing was changed in the application, the indexes or the other session's processes. All findings are from the files in this directory; "not measured" is stated where a measurement was not possible.

## 1. The nine questions

1. **Is our current chunk division correct?** As a retrieval unit, mostly yes: bounded (max 1,724 chars), consistently headed, ids and source links intact. As an evidence unit, not yet: no overlap (0.3%), 29% of part boundaries mid-sentence, provisos/exceptions in a different chunk from the clause they qualify in 5% of continuation parts, no page numbers, no real parent-child links, 31% of judgment chunks carry margin-letter noise, the `judgment_role` labels are unreliable. The reassembly step hides most of this; the prompt cap exposes it again.
2. **Are the five collections organised properly?** The split is a clean, lossless partition (every id in exactly one collection) except 1,516 skipped near-duplicates (454 of them are not true duplicates). The 1,516 difference is fully explained; 2,174 older-schema chunks sit in the splits but not in the chunk file. About 1,900 chunks are assigned by a title heuristic, `legal_other` mixes two schemas, and the default query path does not use the split.
3. **Are we retrieving the right legal documents?** When the question names the act and section or the case: yes (direct, multi-section and case-name categories: hit@4 100%). Overall hit@4 79.5% (39 questions), correct section 71%, correct judgment 58%. Misses are mostly rule bugs rather than model quality (section 3).
4. **Are we retrieving enough relevant context?** Not for law-plus-case-law (hit@4 33%) and not for provisos/exceptions that sit late in a long provision (cut to 1,800 chars). Recall@5/10/20 was **not measured** (see `retrieval_audit.md`, section 1).
5. **Is evidence being lost between agents?** Yes: judgments are dropped from the analysis and opposing-counsel prompt whenever there are 4+ statutes; 29% to 91% of each item's text is shown; a revision can discard verified claims; source urls and chunk ids are removed at the API boundary.
6. **Is the final model generating answers strictly from verified evidence?** No on the baseline path (it passed an invented "Supreme Court's Clarification" in E4). On the agent path every sentence has a real quote, but the checker verifies words, not meaning (5 of 10 probes wrongly accepted), and it can verify a false claim (E4).
7. **Biggest bottleneck?** **B: retrieval and ranking, including query parsing and filters.** 8 of 39 answerable questions had no relevant document in the top 4: 5 are deterministic rule defects (F1 two acts in a question, F2 repealed-status filter), 2 are ranking misses, 1 is a data gap. Both end-to-end failures (E4, E5) began there; the agents then added latency without repairing them. Second: **C/D, context construction** (1,800-char prefix cut, 4-item prompt, kind ordering).
8. **What to fix first?** Section 3, items R1 to R4, in that order.
9. **What can remain unchanged?** Section 5.

## 2. Where the failures come from (task categories A to G)

| Category | Contribution (evidence) |
|---|---|
| A Index/chunking | moderate: no overlap, split provisos, noisy labels, group-key merges; page numbers absent |
| **B Retrieval and ranking** | **largest**: 8 of 39 misses; F1, F2 (5 questions), F5 (state copies fill slots), F3, F4 |
| **C Context construction** | **large for provisos/exceptions**: 34% of BNS s.101 reaches the model; 50% of RTI s.8; 19% to 38% of provisions are longer than the cap |
| **D Agent evidence loss** | **large for law + case**: judgments cut from the prompt, revision drops verified claims, references stripped |
| E Citation verification | moderate: 5 of 10 semantic probes wrongly accepted; E3 and E4 |
| F Final generation | moderate: baseline fabrication (E4), broken structure (E3); mostly a consequence of B and C |
| G Data | real but bounded: SC judgments 2018 to 2026 only; CrPC missing 121 section numbers (438 verified); 38 duplicate judgments; the corpus has IPC/CrPC/IEA but CLAUDE.md says it does not |

## 3. Issues and fixes, ranked

Severity: High = wrong or missing legal answers in common cases; Medium = degrades quality or trust; Low = hygiene.

**R1. Two acts in one question lose the act (HIGH).**
Evidence: Q20, Q22 returned 0 documents; `extract_references("IPC section 420")` attaches IPC, `extract_references("Which BNS section replaced IPC section 420?")` does not. File/function: `backend/app/rag/legal_refs.py: extract_references` (the act is inherited only when `len(find_acts(text)) == 1`; the section pattern claims the span first and drops the act-first match as overlapping). Fix: for a section pattern without an attached act, attach the nearest act mention adjacent to the number ("IPC section 420": the alias token directly before `section`), and prefer the longer act-attached span in the overlap test. Impact: unblocks IPC-to-BNS and CrPC-to-BNSS questions (transition hit@4 50% to be re-measured). Risk: low, parser-only; re-run the parser unit cases.

**R2. Repealed-status filter hides the IPC/CrPC/Evidence Act on the default path (HIGH).**
Evidence: Q34, Q43, Q44 returned 0 documents; the same questions with a section number work. File/function: `query_filters.make_predicate` (`include_repealed`) and `routes.ask_legal_question`. Fix: when `strong_acts(query)` names an act whose stored status is repealed, set `include_repealed=True` (the agent path already does this with `plan["old_law"]`). Impact: restores historical-law questions. Risk: low; repealed text must then carry the existing `STATUS: REPEALED` header (it does).

**R3. Keep the part of a long provision that answers the question (HIGH).**
Evidence: BNS s.101: the model sees 34% and no Exception; RTI s.8 loses clause (j); NI s.138 only just fits. 19% to 38% of provisions exceed the cap. Prompt tokens measured 1.7k to 3.1k of 4,096, i.e. 900 to 2,300 tokens are free. File/function: `rag_pipeline.format_context` (`SOURCE_CHAR_CAP`), `evidence.format_for_prompt`. Fix: do not raise the window. Choose which characters to keep: for a provision longer than the cap keep the opening sentence plus the sentences/parts that contain query terms or start with `Provided`, `Explanation`, `Exception`, and mark any omission explicitly ("[part omitted: Exceptions 1-5]"). Use the free token headroom before changing the model. Impact: exceptions and provisos reach the model; measure with the `must_contain` checks already in `retrieval_questions.json`. Risk: medium (prompt change; re-run the e2e set and the checks).

**R4. Do not let statutes crowd judgments out of the agent prompt (HIGH for law + case questions).**
Evidence: harness S4 (judgments E5, E6 not in the analysis prompt); live E3 lost the court's conclusion chunk. File/function: `agents/evidence.py: EvidenceStore.top`, `reasoning.PROMPT_ITEMS = 4`. Fix: reserve slots per kind (for example at least one judgment when any was retrieved and the question wants case law), and tell the analyst and the user when retrieved items were not shown. Impact: law + case answers can mention case law. Risk: low to medium (prompt length is the limit; keep total characters constant).

**R5. De-duplicate state copies and repeated documents before ranking (MEDIUM-HIGH).**
Evidence: E4 and Q32/Q33: four copies of s.125 filled all slots; 38 judgments exist twice; the Constitution twice; `_group_key` and `provision_key` ignore `doc_id`. File/function: `hybrid_retriever.provision_key`, `corpus_store._group_key`, `evidence._key`. Fix: key on `doc_id` for merging text; for ranking prefer the Central or the named state's version and show the others only when the question names a state or asks about differences; collapse judgments with the same `INSC` number. Impact: frees 2 to 3 slots per affected question. Risk: medium (legitimate state variants must remain reachable).

**R6. Make the citation checker meaning-aware where it matters (MEDIUM-HIGH).**
Evidence: probes P2, P3, P4, P8, P10 and the verified false claim in E4. File/function: `agents/verify.py: check_claim`. Fix, in order of cost: (a) require the quote to be a complete clause containing the claim's key number and its negation/exception words, and reject claims whose polarity words (not, no, except, unless, provided, only) differ from the quote; (b) check that each number sits in the same sentence as its subject in the evidence; (c) for judgments require an `analysis`/`conclusion` item that itself contains the quote; (d) optional second-pass NLI/LLM entailment on the surviving claims. Add the ten probes in `agent_oracle_harness.py` as a regression test. Impact: removes false accepts of the listed classes. Risk: medium (more rejections; compliance already handles a high reject share).

**R7. Revision acceptance should compare verified support (MEDIUM).**
Evidence: harness S6, 3 verified claims became 1. File/function: `orchestrator._run` (`len(bad1) <= len(bad0) and ok1`). Fix: accept a revision only if it keeps every previously verified claim that no objection touches, or has at least as many verified claims. Impact: stops silent loss. Risk: low.

**R8. Surface what the user is not seeing (MEDIUM).**
Evidence: medium objections stay in `flags`; model caveats are hidden; judgments or provisions cut for space are not mentioned; retrieval failure and "no law" give the same message. File/function: `orchestrator._run` (`base["unverified_model_notes"]`, `run_compliance`), `routes.ask_legal_question`, `research.run_research`. Fix: add a deterministic "not shown / not verified" note listing medium objections, truncated items, and distinguish "retrieval error" from "not found". Risk: low.

**R9. Judgment role labels (MEDIUM).**
Evidence: 3 of 16 sampled `conclusion` chunks were conclusions; Navtej has 441 of 784 chunks labelled `conclusion`. File: the external ingestion pipeline (not in this repo; `corpus_store.judgment_parts` takes the first chunk with a role and `verify` step 5 relies on it). Fix: relabel from paragraph position and cue phrases ("we hold", "appeal is allowed") in a copy of the chunk metadata, not by rebuilding vectors; until then, do not use `conclusion` to pick the case summary. Risk: low if done as a metadata-only change on a copy first.

**R10. Source data gaps (MEDIUM, category G).**
Evidence: CrPC 1973 has no chunk for 121 section numbers (s.438 verified absent); judgments are Supreme Court 2018 to 2026 only; 38 duplicate judgments. Fix: re-fetch the missing CrPC sections from the original source and tell users when a requested authority class (High Court, pre-2018) is not in the corpus. Do not rebuild the index; add the missing chunks through the existing live-ingest path. Risk: low.

**R11. BM25 does not index headings (MEDIUM, not measured in isolation).** `bm25_index.build` tokenises `page_content` only. Fix: prepend `heading_context` for BM25 as for the embedding and the reranker. Requires rebuilding the in-memory index (not the Chroma index). Risk: low.

**R12. Fallback when a retrieval leg fails (MEDIUM).** `hybrid_retriever._hybrid` has no try/except around `vector_search` or `bm25.search`. Fix: catch each leg, continue with the other, and log it. Risk: low.

**R13. Preserve references through the agent API (MEDIUM).** `orchestrator._ev_dict` and `_citation` drop `source_url`, `chunk_id`, `doc_id`. Fix: include them. Risk: very low.

**R14. Smaller items (LOW).** `similarity_score = 1 - d/2` is wrong for a cosine index (display only). `outcome` casing. The exact-lookup needle `companies act` matches state acts (Q06). The 1,516 skipped chunks include 454 with their own `doc_id`. `CLAUDE.md` describes the corpus before the full build. The audit's own chat sessions and review `rv-a882c570` remain in the app state.

## 4. Suggested order and expected effect

| Step | Items | Expected effect (to be re-measured with the same 44 questions and the 7 end-to-end cases) |
|---|---|---|
| 1 | R1, R2 | removes 5 of the 8 zero-hit answers; no retrieval model change; very low risk |
| 2 | R3, R4, R13 | provisos/exceptions and judgments reach the model; fixes the E5 cut and the E3 loss |
| 3 | R5, R7, R12 | fewer duplicate slots, no silent claim loss, graceful degradation |
| 4 | R6, R8 | fewer false accepts; transparent output |
| 5 | Measure Recall@5/10/20 and ablate dense/BM25/FlashRank/BGE in an isolated process when memory is free, then decide on `LEGAL_POOL`, top-k and thresholds; then R9, R10, R11 | evidence-based tuning |

## 5. What can remain unchanged

- The index, vectors and the five collections (no rebuild is justified by any finding).
- Chunk size and the heading-prefixed embedding; the `merged()` provision reassembly.
- Exact provision lookup (direct, multi-section and case-name categories: 100% hit@4), `_case_name_matches` (correctly declined the fictional case) and the decline gate (5 of 5).
- RRF fusion, the corpus store, the reference parser's patterns, law mapping service and its conservative stance.
- The agent design principle: the answer is built only from verified claims, the model's free text is never shown, review tasks are never auto-closed, explainer fails closed.
- Model sizes and `num_ctx 4096`: the measured prompts fit with headroom; the problem is what goes into the window, not its size.
