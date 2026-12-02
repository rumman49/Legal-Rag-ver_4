# Verifier improvements (`backend/app/agents/verify.py`)

Before: a claim needed a verbatim/fuzzy 5-word quote, every number/section/act in the claim to exist in the cited text, and
50% content-word overlap. A 3B model rarely copies quotes, so valid claims were rejected; metadata facts (judgment date)
could never pass.

After (`check_claim` returns an auditable `ClaimVerdict`: `status` = verified | needs_check | rejected, `basis`, `coverage`,
`evidence_ids`, `reasons`):
1. **Hard identifier checks stay mandatory and independent of wording**: numbers (number words normalised), section/article/
   rule numbers, act names. Evidence = cited items + their court/date/citation metadata + sibling chunks of the same
   provision. Anything else is rejected.
2. Judgment safety unchanged: a "held" claim resting only on submissions/facts/header is rejected; a submission presented
   as a finding is rejected.
3. Support, in order: verbatim/fuzzy quote -> `quote`; content-word coverage >= 0.6 of the cited evidence -> `paraphrase`;
   >= 0.7 over cited + same-provision chunks -> `multi-source`. 0.4-0.6 or a negation absent from the evidence ->
   `needs_check` (kept out of the answer and reported, never silently approved or rejected). Below 0.4 -> rejected.
4. A supplied quote that is not found is recorded in `reasons` and never counts as support.
5. Every verdict is exported per run as `claim_audit`.

Safety deliberately NOT relaxed: a claim with an unsupported number, section or act is still rejected (tests below).
Known limitation: lexical coverage cannot detect a paraphrase that reverses meaning without a negation word.
