# General improvements and held-out benchmark

## Weaknesses found (measured, not assumed)
1. Evidence reached the analysis model by prefix truncation: it saw only 23-45% of retrieved judgments (provisos/holdings late in the text were lost).
2. Prompt slots were allocated by document kind only: with 4+ statute items, judgments never reached the prompt even when asked for.
3. Situation-style questions were never decomposed into legal issues, so statute-vocabulary retrieval found nothing.
4. Several named landmark judgments are not in the corpus at all (Arnesh Kumar, D.K. Basu, Shreya Singhal, Maneka Gandhi, Joginder Kumar, Lalita Kumari); the "Puttaswamy" judgment present is the 2018 Aadhaar case. Corpus gaps, not retrieval bugs.
5. After the verifier fixes, almost every remaining failure is a human-review hold caused by a 3B opposing-counsel "high" objection (12 of 13 review reasons in this run).

## General changes (all behind LEXCREW_GENERAL, default on; 0 restores old behaviour)
Relevance-based evidence compression (keeps provisos/exceptions/holdings), 6400-char budget, reserved judgment slots, issue-spotting through the existing supervisor call for situation questions, deterministic "Sources used" block (case name/court/year/citation/part). Files: agents/evidence.py, reasoning.py, orchestrator.py, research.py, registry.py. Tests: test_general_improvements.py (11), full suite 104 OK.

## Held-out benchmark (40 questions never run or tuned on; mechanical corpus gold; qwen2.5:3b; same scorer)
| System | Fully correct | Punishment | Judgment | Lay | Citation support | Held for review | Declined | Avg / median latency | LLM calls |
|---|---|---|---|---|---|---|---|---|---|
| Baseline | 37/40 (92.5%) | 20/20 | 9/10 | 8/10 | 97.4% | 0% | 2.5% | 9.2 / 9.1 s | 0.97 |
| Agents, old | 32/40 (80.0%) | 16/20 | 9/10 | 7/10 | 97.1% | 10% | 12.5% | 16.7 / 14.2 s | 2.73 |
| Agents, new | 33/40 (82.5%) | 18/20 | 9/10 | 6/10 | 100% | 15% | 15% | 16.7 / 15.8 s | 2.90 |
Retrieval (shared retriever): recall@4 95.0%, precision@4 83.5% (lay: recall 80%, precision 64%).

## Reading
- New vs old agents is +1 question (+2.5 points): within noise on 40 questions. Items flipped both ways (3 improved, 2 regressed). The general changes did not measurably generalise better.
- Multi-agent is still below baseline on this split (82.5% vs 92.5%); 5 of the 7 new-agent failures are human-review holds.
- Not measured: legal reasoning accuracy, answer completeness (no independently verified gold). Refusal questions excluded (several were used while developing).
- The 40 are a different split from the earlier 90% result; that earlier number was tuned on its own questions and should not be read as generalising.

## Limitations / next
Opposing-counsel holds dominate. A change (hold only when an objection is corroborated by a deterministic signal) would raise the score but relaxes a review rule, so it needs your decision. Lay retrieval precision (64%) is the next retrieval target.

## Addendum: corroborated-objection rule
A model's high-severity objection now holds an answer only if a deterministic check backs it (conflicts, repealed law, a weakly verified or needs_check target claim, or an exception/proviso present in the evidence and missing from the claim); otherwise it is a flag. Same 40 held-out questions, same model: agents-new 33/40 -> 36/40 (90.0%), held for review 15% -> 5%, declined 15% -> 5%, lay 6/10 -> 8/10; baseline 37/40. CAVEAT: the rule was designed after reading this split's failures, so this split is no longer a clean held-out test for it. Tests: 111 OK. Data: heldout_corroborated_rule.json.
