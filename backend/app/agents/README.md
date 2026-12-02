# Multi-agent legal research layer

Sits **on top of** the existing hybrid retriever (vector + BM25 + reranker + corpus store). It does not add another
retrieval system. The old `/api/ask` and `/api/agent/ask` endpoints are unchanged.

```
Question → Supervisor (Nexus) → [Legislation | Rules & Regs | Case-law research]  (parallel, no LLM)
        → shared EvidenceStore (E1, E2 … each tagged legislation / rule / judgment)
        → Legal Analysis (LLM, JSON claims with evidence ids + verbatim quotes)
        → Opposing Counsel (LLM, skipped for pure provision look-ups)
        → one revision cycle if a medium/high objection exists (kept only if not worse)
        → Citation Checker (deterministic)  → Compliance (deterministic)
        → Human Review queue (when required)  → Explainer (LLM, validated)  → final answer
```

## What is an LLM and what is plain Python

| Agent | Kind | Notes |
|---|---|---|
| Supervisor | deterministic, LLM only for multi-part questions | topic/intent/act/state routing by regex + `legal_refs`; 1 LLM call splits a complex question |
| Legislation / Rules / Case-law research | deterministic | existing retriever with type filters; each keeps only its own kind |
| Legal Analysis | LLM | claims must carry evidence ids and a verbatim quote |
| Opposing Counsel | LLM | objections may only reference evidence ids that exist |
| Citation Checker | deterministic | quote match, numbers, section refs, act names, judgment part, lexical support |
| Compliance | deterministic | risk flags, status/amendment, mixed jurisdiction, old-law mapping, review triage |
| Explainer | LLM | output rejected if it adds a number or an unknown `[E#]` tag |
| Human Lawyer | human | review queue + named-reviewer decision API. No LLM ever approves |

The user-facing answer is **assembled from verified claims only**. Free-form model text (including the model's own
"caveats") is never shown; it is returned separately as `unverified_model_notes`.

## Safety rules enforced in code (`verify.py`, `reasoning.py`, `orchestrator.py`)

* A claim is dropped unless: its evidence ids exist and come from the corpus, its quote is found (exact or ≥0.9 fuzzy)
  in the cited text, every number / section / act name in it occurs in the cited evidence, ≥50 % of its content words
  occur in the evidence, and (judgments) a "held" claim does not rest on counsel's submissions or the facts.
* No verified claim → the fixed decline message (no LLM involved).
* Historical/repealed or amended law, Central-vs-State mixing, IPC+BNS mixing, old-law (IPC/CrPC/IEA) questions,
  personal-advice questions, >34 % rejected claims, or an unresolved high-severity objection → **pending human review**:
  the answer is returned as `PROVISIONAL DRAFT — NOT APPROVED`, the Explainer does not run until a human approves.
* Old→new section mappings are never asserted: the transition table's provenance is not verified, so such answers go to review.
* Locked agents (supervisor, analysis, citation checker, compliance, human review) cannot be disabled.
* Case-law research is operational only if judgments are indexed (`research.case_law_status`); a gap is reported, not hidden.

## Ollama configuration

Environment (`backend/.env`): `OLLAMA_BASE_URL`, `OLLAMA_MODEL` (default shared model). Runtime settings live in
`data/agents/state.json` (edited via the Control Center or `PUT /api/agents/settings`).

* **Mode A – shared (default):** one model for every LLM agent (`shared_model`). Only one model is resident in VRAM.
* **Mode B – individual:** set `mode=individual` and give agents their own `model`; agents without one use the shared model.
  `GET /api/agents/validate` checks that the endpoint is reachable and that every model in use has been pulled.
* `num_ctx` defaults to **4096**. On an 8 GB GPU that also hosts the embedder and reranker, 6144 stalled a 7B model
  for minutes. Evidence per call is budgeted to ~4.8k characters to fit.
* Loading two different Ollama models on that GPU causes swapping; prefer shared mode unless you have the VRAM.
* `ollama pull qwen2.5:7b` (or the model you set) before use. Nothing here needs a cloud key.

## API

`POST /api/agents/ask {query, languages?, explain?, use_external?}` — returns `status` (`answered | declined |
pending_human_review | error`), `answer`, `claims`, `rejected_claims`, `evidence`, `citations`, `compliance`,
`objections`, `simple_explanation`, `llm_calls`, `trace`, `review_id`.

Admin (localhost only, or `X-Admin-Token` equal to `AGENT_ADMIN_TOKEN` when that variable is set): `GET /api/agents`,
`PUT /api/agents/settings`, `PUT /api/agents/registry/{id}` (+ `/history`, `/restore`, `/test`), `GET /models`, `/validate`,
`/gpu`, `/logs`, connectors CRUD + `/health` + `/test`, `GET /reviews`, `POST /reviews/{id}/decision`.
UI: `/static/agents.html`.

## External integration hub (`connectors.py`)

REST, OpenAI-compatible, Ollama, MCP (HTTP JSON-RPC only; stdio servers are **not** supported) and whitelisted internal
Python agents (`law_mapping_lookup` is the only one). Each has endpoint, auth (name of an env var, never the secret),
input/output JSON schema, timeout, retries, health check and an enable switch (disabled by default). Responses are size-capped,
schema-validated, sanitised, flagged if they look like instructions, and returned as `external_findings` marked
`untrusted-unverified`. They are never evidence, never put into a system prompt, never able to change permissions.
No external service is configured out of the box; none has been tested against a live third-party service.

## Tests and benchmark

* `backend/tests/test_agents.py` – 26 tests, no Ollama/corpus needed (`.venv\Scripts\python.exe -m unittest backend/tests/test_agents.py`).
* `benchmark/agent_bench.py` – see its docstring; grading is automatic and strict but is a proxy, not a lawyer's review.
