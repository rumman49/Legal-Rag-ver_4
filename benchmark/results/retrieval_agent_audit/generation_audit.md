# Answer generation audit

Paths: baseline `/api/ask` and `/api/ask/stream` (`rag/rag_pipeline.py: run_legal_rag_chain`), and the multi-agent answer (`agents/reasoning.py: compose_answer`). Live model: Ollama `qwen2.5:3b` for the baseline (`.env`: `OLLAMA_MODEL`) and `qwen2.5:7b` for the agents (registry `shared_model`), both with `num_ctx = 4096`.

## 1. Does the model receive enough evidence?

**Baseline prompt (measured with Ollama's own tokenizer, `prompt_budget.json`, real indexed provisions, `style=detailed`):**

| Prompt | System prompt chars | Sources chars | Prompt tokens | Left in the 4,096 window | Answer cap (`OLLAMA_NUM_PREDICT`) |
|---|---:|---:|---:|---:|---:|
| NI s.138 alone | 4,720 | 2,228 | 1,738 | 2,358 | 450 |
| RTI s.8 + 3 more | 4,720 | 6,849 | 2,605 | 1,491 | 450 |
| BNS s.101 + 3 more | 6,879 | 4,695 | 2,950 | 1,146 | 450 |
| BNSS s.35 + 3 more | 7,420 | 5,007 | 3,148 | 948 | 450 |

- No prompt exceeded the window, so Ollama's silent head-truncation is not occurring in these cases (it was a risk the source comments describe). About **500 to 1,100 tokens of the window stay unused** even in the worst measured case. The window is not what limits the answer; the 1,800-character cap per source is.
- The system prompt (4.7k to 7.4k characters, 1,200 to 1,900 tokens) is 40 to 70% of the prompt. It states the language directive twice and carries long grounding rules. This is a budget cost on a 3B/7B model, not a defect in itself.
- Each source is cut to **`SOURCE_CHAR_CAP = 1,800` characters** from the start (`format_context`) and a `…` is appended. Provisions longer than the cap: act 19%, judgment 38%, rule 21%, notification 19% (`chunking_audit.md`). The cap keeps the beginning and drops the end, which is where provisos, explanations, exceptions and (for judgments) the operative order sit.
- Agent prompt: at most 4 evidence items, 1,200 characters each when four are present, no truncation marker (`agent_audit.md`, 2.1 and 2.2). Measured prompt for 4 items: 5,512 characters; the analysis max output is 700 tokens.

**What survives the cap, measured on the real provisions (`agent_oracle_results.json -> generation_context_truncation`):**

| Provision | Full chars | Shown to the model | Required text present in what the model sees |
|---|---:|---:|---|
| NI s.138 | 1,950 | 1,795 (92%) | "thirty days", "fifteen days", "Explanation": all present |
| BNS s.101 (murder) | 5,291 | 1,797 (34%) | **"Exception 1" absent, "Exception 5" absent**: the model sees the rule and no exception |
| RTI s.8 | 3,630 | 1,800 (50%) | **"personal information" (clause (j)) absent**; later provisos present |
| BNS s.103 | 456 | 456 (100%) | all present |
| CrPC s.125 | 3,391 | 1,796 (53%) | "Explanation", "Provided" present |

Across the question set, the same effect on retrieved text (`retrieval_eval.json`): Q11 "desertion" is outside the first 1,800 characters of the retrieved HMA s.13, Q18 "personal information" likewise.

## 2. Do the right chunks reach generation, and are numbers and names preserved?

- Section numbers, act names, jurisdiction and status are preserved in the source header (`source_header`): `Applies: <State> only`, `STATUS: REPEALED`, `Amended by`, judgment part labels. This part is good.
- The right chunks do not always get there: E5 (exceptions to murder) retrieved BNS s.105 first and the Exceptions of s.101 were cut by the cap; E4 (section 125 CrPC + Supreme Court) received four copies of section 125 and no judgment.
- **Citations point to a provision, not to the supporting passage.** `citations` lists every retrieved document (up to 6 with cross-references) with `snippet` = the whole merged text and a synthetic percentage (`score_val`: a rerank score mapped to 80 to 98%, 98 for any exact match). The percentage is a display mapping, not a measured probability. The `[Source n]` tags in the text are the only link between a sentence and a source, and they are not checked for sentence-level support. No page number (`page_start: null`), but `source_url` is returned.

## 3. Does the model add facts that are not in the evidence?

Yes, in 1 of the 5 answerable end-to-end questions the baseline fabricated outright, and the checks let it through.

- **E4 (live):** "Is a wife entitled to interim maintenance under section 125 CrPC and what did the Supreme Court say about it?" The four sources were four copies of section 125; **no judgment was retrieved**. The answer nevertheless has a section "Supreme Court's Clarification" ("Section 125 does not apply ... physical or mental abnormality or injury"; "the Court has ruled that the Magistrate may order the father of a minor female child ...", which paraphrases the statute text). The repair step removed one sentence and appended "statements that the retrieved sources do not support were removed"; the rest stayed. `verification.ok = true`.
- Why the baseline check passes it: `check_answer` verifies that **section/article numbers cited in the answer exist somewhere in the context text**, that act names exist in the context and that `[Source n]` indices exist. It never compares the meaning of a sentence with a source, and any number appearing anywhere in the sources (including cross-references) counts as supported.
- **E3 (live, baseline):** substance plausible, but the Markdown is broken: "## Short answer / Based on the information provided in the sources, the Supreme Court in Rajnesh v." then "## Details / - Neha & Anr. decided ..." The structure repair (`ensure_structure`) split a sentence at a full stop in "v.".
- **E5 (live, both paths):** the baseline says section 105 "outlines the exceptions under which culpable homicide is not considered murder" and lists murder conditions as exceptions. The agent path produced a claim about s.105 as well. Both are wrong; both were built on the wrong top-ranked provision with the real exceptions never shown to the model.
- E1 and E2 (direct lookup, multi-section): correct on both paths. The baseline quotes the provision verbatim when the question is a bare "section N" lookup; for E1 it printed the whole of s.138 including the proviso and the Explanation.

The multi-agent path is stricter: every sentence must carry a quote found in the evidence, but the checker misses reversed meaning, dropped qualifications and swapped parties (5 of 10 probes wrong, `agent_audit.md` section 3). E4 on the agent path produced one verified claim, "Section 125 ... does not explicitly mention wives", which is **false** (section 125(1)(a) names "his wife"); it passed with real quotes and was held for human review only because the evidence was repealed and mixed Central and State copies.

## 4. Exceptions, qualifications, contradiction, uncertainty

| Question | Baseline | Multi-agent |
|---|---|---|
| Do exceptions and qualifications survive? | only if within the first 1,800 characters (not for BNS s.101 or the end of RTI s.8) | only if the analyst makes them a verified claim; the model's caveats are returned separately and never shown; the Explainer cannot add them |
| Contradictory sources | the prompt tells the model to point out conflicts and identify each version; E4 had four copies including state-amended text but the answer did not say they differ | `detect_conflicts` adds a deterministic note ("Evidence mixes Central and State law") |
| Uncertainty | ends with fixed lines ("verify the latest amended text", "not legal advice"); no statement about truncation | `risk` level, flags, human-review hold, banner "PROVISIONAL DRAFT - NOT APPROVED" |
| Law vs interpretation vs factual assumptions | not separated; the model chooses the structure (Short answer / Details / Important) | not separated; a flat list of claims with `[E#]` tags |
| Old law vs new law | prompt has transition rules, but the offence mapping file is absent and the transition questions are declined in retrieval (F1) | flags "no verified old-to-new section mapping is available" and holds for review; never asserts a mapping (`mapping_ok = False` is hard-coded) |

## 5. Model and budget constraints

- The prompt/answer budget is not the binding constraint (section 1). Raising `num_ctx` is **not** the recommended lever: a better use of the same ~900 to 2,300 free tokens is selecting the part of a long provision that answers the question (the clause plus its provisos and exceptions) instead of the first 1,800 characters.
- Latency on the shared GPU: baseline 21 to 51 s per answer; agents 25 to 175 s (E3: 3 LLM calls, 110 s of LLM time). Do not add agents or revision passes before the evidence problems in `agent_audit.md` are fixed.
- Generation settings: temperature 0.1, `num_predict` 450; the 3B model is the baseline default while the 7B is used by the agents, so the two paths are not compared on equal footing in `end_to_end_results.json`.

## 6. Verdict

The model is **not** generating strictly from verified evidence on the baseline path: it receives truncated, sometimes wrong or duplicate evidence, and its output is checked only for the existence of cited numbers, act names and source indices. The multi-agent path is closer to "verified evidence only" but verifies lexical support, not meaning. Both paths decline correctly when nothing relevant is retrieved (E6, E7), which is the strongest safety property seen.
