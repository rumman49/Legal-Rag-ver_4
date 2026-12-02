# Before / after (40 questions, qwen2.5:3b shared, same scorer, same corpus)

| Metric | Baseline RAG | Multi-agent BEFORE | Multi-agent AFTER |
|---|---:|---:|---:|
| Fully correct | 85.0% (34/40) | 50.0% (20/40) | **90.0% (36/40)** |
| Partial / incorrect | 0 / 6 | 1 / 19 | 1 / 3 |
| Punishment | 100% | 80% | 80% (8/10, 1 partial, 1 held) |
| Judgment | 100% | 10% | **100% (10/10)** |
| Lay | 100% | 10% | 90% (9/10) |
| Out-of-corpus refusal | 40% | 100% | 90% (9/10) |
| Citation accuracy | 100% | 100% | 100% |
| False-decline rate | 0% | 63.3% | 6.7% |
| Evidence support (claims verified) | – | 65.0% | 88.2% |
| Avg latency (p95) | 30.6 s (80.6) | 49.7 s (119.5) | 42.0 s (107.4) |
| LLM calls / question | 0.85 | 2.17 | 1.88 |
| Held for human review (not counted) | 0 | many | 2 (both content-correct) |

Median latency was not recorded by the benchmark script. Unsafe answers: none observed in the scored rows (no answer
contained a number/section/act absent from its cited text); this is not an independent safety audit.

## Read this before quoting 90%
- 90.0% is the measured result on these 40 questions. It was reached after tuning on exactly these questions' failures, so it
  is **not** held-out evidence. The larger 85-question evaluation was **not run**; that is the real test.
- The 36 rows come from two runs (35 from `fixed_v2`, 5 re-run in `fixed_v3` after the last compliance change). A single clean
  full rerun was not done. The 5 re-run rows were exactly those held for human review.
- The 3B model is still weak: much of the answer text is now verbatim statute text chosen deterministically.
- Remaining failures: pun-1 (held: Opposing Counsel's objection is arguably right, s.27(2) allows life), lay-8 (held: objection about
  "unlimited company"), pun-6 (Companies Act s.337, partial), ref-8 (IPC defamation question answered from BNS instead of declined;
  a genuine refusal failure, cause not investigated).
- Scoring detail: `answer_bench.py` was edited by another session during this work to also report "held" drafts; the counting
  rule for fully-correct (held drafts not counted) is unchanged.
