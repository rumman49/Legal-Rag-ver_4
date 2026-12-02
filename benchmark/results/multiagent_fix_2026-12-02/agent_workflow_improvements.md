# Workflow improvements

| Change | Where | Why |
|---|---|---|
| Scope gate (foreign law, outcome prediction, evasion) declines before retrieval/LLM | `extractive.scope_gate` | deterministic refusal, saves LLM calls |
| Baseline-retriever retry when typed agents return nothing / no judgment for a case-law question | `research.baseline_fallback` | reuses the existing retriever; no new retrieval system |
| Extractive fallback: if no model claim verifies (or the model is down), claims are copied verbatim from the evidence and go through the same verifier | `extractive.extractive_claims` | no invented text; removes decline-on-one-bad-claim |
| Judgment date / citation questions answered from recorded metadata, verified | `extractive.metadata_claims` | the date is not in paragraph text |
| Rejected claims are dropped, not fatal; share of rejected claims no longer forces review | `reasoning.run_compliance` | evidence-aware decisions |
| Human review kept for: repealed law (unless the question is historical), differing texts of one provision, unverifiable old-law mapping, advice on personal exposure ("should I", "am I liable"), and a high objection that still overlaps a verified claim | `run_compliance` | reserved for genuinely uncertain/high-risk |
| "my husband / my employer" now yields a "general information, not advice" note instead of review | `research.PERSONAL` vs `PERSONAL_ADVICE` | lay questions are informational |
| Objection to a draft claim the verifier already rejected is considered resolved | `run_compliance` | found in the re-run review queue |
| Analysis-model failure no longer ends the run with an error | `orchestrator` | falls back to extractive claims |

Unchanged safety: citation checker, compliance and human review cannot be disabled; model free text (caveats, objections) never
enters the answer; explainer still rejects added numbers.
Not changed: baseline retrieval code. LLM calls/question did not drop meaningfully (1.95 vs 2.17); the Opposing Counsel and
revision calls remain.
