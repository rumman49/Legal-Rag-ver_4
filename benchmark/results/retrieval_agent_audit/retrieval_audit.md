# Retrieval pipeline audit

Pipeline audited: query parsing (`legal_refs.py`, `query_filters.py`) -> exact lookup (`CorpusStore.find_provisions`) -> dense (`CorpusStore.vector_search`, e5-base, Chroma HNSW cosine) + BM25 (`bm25_index.py`) -> reciprocal-rank fusion -> FlashRank MiniLM -> BGE-v2-m3 + legal priors (`reranker.legal_rerank`) -> thresholds -> `merged()` provisions (`hybrid_retriever.py`).

## 1. What was measured, and what was not

- **Measured:** 44 questions with **manual gold labels** (`retrieval_questions.json`, written before any run; 39 with relevant answers, 5 that must be declined) sent to the live server's `/api/ask`. The production depth is `top_k=4` (the route hard-codes it), so every metric below is **@4**. Raw responses: `retrieval_http_raw.json`; scoring: `scripts/evaluate_retrieval.py` -> `retrieval_eval.json`. Gold = (document id, section) or judgment document id. Relevance 2 = exactly what was asked, 1 = directly related. Everything is manual; nothing is inferred automatically.
- **Not measured: Recall@5, @10, @20 and Precision@5.** The route cannot return more than 4 documents, and loading a second copy of the 1.2M-chunk corpus plus the HNSW index in an audit process was not safe: at the time, three other processes held about 22 GB each and Windows reported committed memory at 96.5 of 97.7 GB. Starting a fourth would have risked another session. I did not substitute estimates. Stage ablations (dense only, BM25 only, fusion, each reranker) were therefore also not run. To run them later, start an isolated process when memory is free and call the existing `store.vector_search`, `bm25.search`, `LegalHybridRetriever._hybrid` with `top_k=20`; no new retrieval code is needed.
- Precision@4 is a **lower bound**: retrieved items I had not labelled count as not relevant. Unlabelled items are listed per question in `retrieval_eval.json` (`unlabelled_in_top4`).
- 44 questions is a small set. Treat rates as indicative; the failure causes listed below are individually verified and are the more reliable result.
- The repository's earlier benchmarks (`benchmark/results/full5.txt`: "hit@4 98.1%") use questions generated from the corpus itself (gold = the section the question was generated from). They are circular and easier than this set; I did not rely on them.

## 2. Results at k=4 (39 answerable questions)

| Metric | Value |
|---|---:|
| Hit@4 (any relevant item in the top 4) | **79.5%** |
| Recall@4 (share of rel-2 gold items found) | 73.1% |
| Precision@4 (lower bound) | 59.0% |
| MRR | 0.756 |
| nDCG@4 (graded; a gold item earns gain once) | 0.689 |
| Correct Act / case retrieved | 82.1% |
| Correct section retrieved (statute questions with a section gold) | 71.0% |
| Correct judgment retrieved (questions with a judgment gold) | 58.3% |
| Correct decline on questions that must be declined (5) | 5 of 5 |
| Mean latency per question (with answer generation, shared GPU) | 11.1 s |

| Category | n | Hit@4 | Recall@4 | P@4 (lb) | MRR | nDCG@4 |
|---|---:|---:|---:|---:|---:|---:|
| direct section lookup | 6 | 1.00 | 1.00 | 0.88 | 1.00 | 1.00 |
| multiple sections | 4 | 1.00 | 1.00 | 0.88 | 1.00 | 1.00 |
| case-name lookup | 4 | 1.00 | 1.00 | 0.88 | 1.00 | 1.00 |
| exceptions / provisos | 4 | 1.00 | 1.00 | 0.44 | 0.88 | 0.82 |
| judgment research | 4 | 0.75 | 0.75 | 0.69 | 0.75 | 0.71 |
| interpretation (plain language) | 5 | 0.80 | 0.80 | 0.20 | 0.70 | 0.64 |
| historical / repealed law | 5 | 0.60 | 0.60 | 0.60 | 0.60 | 0.53 |
| IPC-to-BNS transition | 4 | 0.50 | 0.00 | 0.50 | 0.50 | 0.13 |
| legislation + judgments together | 3 | 0.33 | 0.17 | 0.08 | 0.17 | 0.13 |

The pipeline is strong where the question names the act and the section or the case, and weak everywhere a real research task needs combination, history or transition.

## 3. Failures, each traced to a cause

| # | Question | What happened | Cause (file, function) |
|---|---|---|---|
| F1 | Q20 "Which BNS section replaced IPC section 420?" and Q22 "BNSS equivalent of CrPC section 154?" | **0 documents, answer = decline.** | `legal_refs.extract_references`: `section 420` is claimed first by `_P_SECTION` without an act; the act is attached only when the whole query names exactly one act (`len(acts) == 1`). Two acts in one question (BNS and IPC) leave `act_needle=None`, the reference becomes a "bare section", and `_hybrid` then restricts candidates to the two named acts after the repealed-status predicate has already removed the IPC. Checked in isolation: `extract_references("IPC section 420")` -> act IPC; `extract_references("Which BNS section replaced IPC section 420?")` -> act None. A transition question is a headline use case. |
| F2 | Q43 "What was the offence of adultery under the Indian Penal Code?", Q44 "Explain criminal breach of trust under the IPC", Q34 "Is adultery still an offence ... IPC section and the Supreme Court judgment" | **0 documents.** The same questions with a section number (Q35, Q37, Q03) succeed. | The IPC, CrPC and Evidence Act are stored with `status=repealed`. `query_filters.make_predicate` drops repealed documents unless the question contains words like "repealed/old law/historical". Exact lookup bypasses the predicate, `_hybrid` does not; `strong_acts` then leaves no candidate. The agent path avoids this (`plan["old_law"]` sets `include_repealed`); the baseline `/api/ask` path does not. |
| F3 | Q10 "How long can police keep an arrested person before producing them before a magistrate?" | Miss: Madras District Police Act s.23, a state rules text, BNSS s.187, Constitution Art. 22. The target BNSS s.58 (24 hours) is absent. | Ranking miss on a plain-language question; cause not isolated because stage ablation could not be run. BNSS s.187 (detention beyond 24 hours) was retrieved, so the neighbourhood is right. |
| F4 | Q27 "Do daughters have equal coparcenary rights ... Supreme Court judgment" | Miss: Vineeta Sharma v. Rakesh Sharma (2020) is in the corpus (`57ef1f14d1f2`, 227 chunks) but four unrelated judgments came back. | Dense/BM25/rerank miss on a lay description of a case; not isolated. |
| F5 | Q32 125 CrPC + Supreme Court; Q33 438 CrPC + Sushila Aggarwal | 4 of 4 slots filled by **the same section 125 from four documents** (two Central CrPC copies plus Punjab and Delhi), no judgment retrieved; for 438 only state copies came back because the central CrPC has no section 438 chunk (data gap, `chunking_audit.md`). | Four separate documents carry section 125 of the CrPC (two Central copies, Punjab, Delhi; E4 evidence statuses: Central repealed x2, Punjab and Delhi in force). Nothing de-duplicates by provision across documents and the question names no state, so state copies take slots that a judgment should have had. Judgments were not retrieved at all in this run, although `case_law_research` was planned (cause not isolated). | section` (`provision_key`) with names compared lower-cased, so the central act and its state-amended copies (which carry the same title) are separate documents only when their titles differ in text. State copies are rated as strongly as the central act, and a question that names no state gets them anyway. |
| F6 | Q06 "Section 2 of the Companies Act" | Correct first, then s.2 of three state "Non-Trading Companies" acts. | Exact lookup uses a substring needle (`companies act`), so state acts whose titles contain it match. Wrong results rank below the right one but spend slots. |
| F7 | Q07 "punishment for murder", Q17 "exceptions to murder", Q08 "cheque bounced" | Rank 1 is a neighbouring provision (BNS 105 culpable homicide not amounting to murder, ahead of 103 and 101); Q08 returns an unrelated Banking Act s.4 and a payment-systems provision in the top 4. | Ranking noise among legally neighbouring provisions; precision is low for lay questions (P@4 lower bound 0.20). |

## 4. Answers to the specific questions

- **Is dense retrieval working?** Yes. Section, case-name and multi-section queries hit. One scoring defect: the collections use `hnsw:space = cosine` (distance = 1 - cosine), but `CorpusStore.vector_search` computes `similarity = 1 - d/2` (formula for squared-L2). Ranking is unaffected; the displayed fallback score (only used when `rerank_score` is missing) is inflated. Low.
- **Is BM25 searching the right corpus?** It indexes every chunk of the corpus store (1.2M) but only `page_content`, not `heading_context` (`bm25_index.build`). Dense embeddings and both rerankers see the heading; BM25 does not, so continuation chunks cannot be found by section-heading words. Medium (not measured in isolation).
- **Is hybrid fusion correct?** The RRF itself is correct (k=60, summed over lists keyed by provision). Two design effects: statutes and central acts get 2 to 4 extra candidate lists on non-case-law questions (intentional prior), and a provision with several chunks in one list collects several votes.
- **Is the reranker improving relevance?** Not measurable here (no ablation). Design facts: FlashRank MiniLM (an English web-passage model) keeps only 10 candidates (`LEGAL_POOL`) for the BGE model; BGE sees at most the first 1,800 characters (and 384 tokens) of a chunk; thresholds `LEGAL_MIN_STATUTE=0.62` and `LEGAL_MIN_SCORE=0.65` were calibrated on the corpus-generated benchmark. The decline gate worked on 5 of 5 must-decline questions, but did not stop confident wrong answers (F3, F7).
- **Do metadata filters exclude relevant documents?** Yes, F2: the repealed-status filter removes the whole IPC/CrPC/Evidence Act on the default path unless the question uses a magic word. `vector_search` also over-fetches only `k*5 = 200` nearest chunks from all 1.2M and filters afterwards, so a narrow filter can starve the results (code-level; not measured).
- **Are Act names and section numbers recognised?** Yes for 18 aliased acts plus any act whose full title is in the query (`act_named_in`), with the two-act defect F1 and a substring-needle ambiguity (F6; IPC amendment acts also contain "Indian Penal Code"; Q05 survived).
- **Old and new legislation handled safely?** Unsafe in one direction: transition questions that name both acts are declined (F1), and the old-law question without a number is declined (F2). In the other direction it is cautious: the agent path always escalates repealed-law answers to human review. `data/mappings/transition_mappings.csv` is absent, so the offence-catalogue fallback is used.
- **Do case names `A v. B` trigger judgment retrieval?** Yes: 4 of 4 correct (Q28 to Q31); the fictional "Ramesh Kumar v. State of Atlantis" (Q40) and the 1973 Kesavananda case that is not in the corpus (Q42) were correctly declined (`_case_name_matches`).
- **Are judgments retrieved when case law is needed?** For explicit research questions, 3 of 4. When a question mixes law and cases (Q32, Q33, Q34) none came back (F5, F2).
- **Are provisos and exceptions retrieved?** The provision is retrieved (Q16, Q18, Q19 rank 1) and the full merged text contains them (Q16: "thirty days", "fifteen days" present). They are lost later, at the 1,800-character prompt cap: for Q17 `Exception 5` is absent from the retrieved text even before the cap (the wrong provision ranked first), and for Q18 `personal information` (clause (j)) is outside the first 1,800 characters. See `generation_audit.md`.
- **Do duplicates consume context?** Yes: F5, plus 38 judgments stored twice, the Constitution stored twice (Q04 returns both, which is correct there), and judgment questions returning 4 chunks of one case (Q25, Q26, Q29, Q30, Q31), which is good for one case and leaves no room for a second authority.
- **Are relevant documents lost during de-duplication?** Yes, in two places. `provision_key` compares act names case-insensitively and ignores `doc_id`, so a central act and a same-titled copy collapse into one candidate. `CorpusStore._group_key` merges text from different documents in 28% of schedule groups and 1.6% of act groups (`chunking_audit.md`).
- **Are top-k and thresholds appropriate?** top_k=4 fits the 4,096-token model window (measured: prompts are 1.7k to 3.1k tokens, `generation_audit.md`) but is too small for a two-authority question. I do not propose a new value: Recall@k for k>4 must first be measured (section 1).
- **Is there a fallback when one retrieval method fails?** No. `_hybrid` calls `vector_search` and `bm25.search` without try/except; an exception in either aborts the retrieval, and the route catches it and answers "I could not find ... in my legal database" (`routes.py`, `retrieval failed; answering with no provisions`). A failure and an absence look identical to the user. Medium.

## 5. Live-run caveats

The audit questions created sessions named `audit-ret-Q01 ... Q44` and `audit-e2e-E1 ... E7` in the app's MySQL chat store (one user and one assistant message each). The agents also appended to `data/agents/logs.jsonl` and `data/agents/runs/`, and created review task `rv-a882c570` (E4), which is left **pending**. I did not delete or close any of them.
