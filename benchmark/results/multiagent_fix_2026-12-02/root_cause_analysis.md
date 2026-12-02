# Root cause analysis: 19 multi-agent failures (answer_bench_fast.json, qwen2.5:3b, 40 questions)

Evidence used: the stored rows of `answer_bench_fast.json`, a retrieval replay of the failing questions (agent research vs
baseline retriever; 9 judgment, 2 punishment questions fully replayed, lay questions replayed through the final pipeline),
the code of every stage, and the review queue of the re-run. **Confidence column** says what was observed vs inferred.

## Failure matrix

| Question | Cat. | Expected | Actual (original run) | Stage | Root cause | Conf. |
|---|---|---|---|---|---|---|
| pun-0, pun-1 | punishment | answer "7 years" | correct draft, status `pending_human_review`, scored declined | G Compliance | held for human review although the claim was verified (1 verified, 0 rejected). Original review reason was not logged; in the re-run the same pattern was a high-severity objection from Opposing Counsel | observed (re-run) / inferred (original) |
| jd-date x6 (489b…, 9e9d…, d18a…, ece1…, c659…, b6e5…) | judgment | decision date | canned "could not find" decline, 1 claim rejected, 0 verified | E Verifier (+H) | retrieval was correct (replay: right judgment, conclusion/analysis paragraphs at the top). The 3B model's claim failed the mandatory verbatim 5-word quote, and the date lives in metadata, not in paragraph text, so a correct date claim also failed the number check | observed |
| jd-date-d0bb, 6d35 | judgment | decision date | correct date, held for review | G | same as above: objection / review hold on a correct answer | observed |
| jd-date-f5d8 | judgment | decision date | partial: "held ..." sentence, no date | C/D | model did not extract the date; claim was a fragment | observed |
| lay-0, lay-2 | lay | answer from BNS | canned decline, 1 claim rejected | E | single model claim failed quote matching, whole answer declined (no partial answer, no retry) | observed |
| lay-1,3,4,6,7,8,9 | lay | answer from the right act | content present, held for review, scored declined | G | `personal_advice` regex fired on any "my husband / my employer"; rejected-share >34% forced review; lay-4 and lay-9 also had a claim that merely repeated the question | observed |
| (all) | – | – | 63% false decline | G/E | decision path: any single weakness escalated the whole answer (decline or human review) | observed |

Failure types A (retrieval missed the source) and I (scorer mis-scored a valid provisional answer) were **not** the cause:
retrieval matched baseline in every replayed case. Note on I: the scorer deliberately counts a held draft as not-answered;
that rule is unchanged (a draft nobody approved is not a delivered answer).

## Notes
- The verifier correctly rejected unsupported text in several cases (F), e.g. a wrong date `2023-01-19`. The problem was
  that rejection of one claim removed the whole answer.
- Opposing Counsel (3B) raises "high" objections against draft claims the verifier has already removed; compliance still held
  the final, verified answer.
- Unexamined: ref-8 (IPC question answered from BNS) and pun-6 (Companies Act s.337, partial) are still failing and were not
  root-caused in this pass.
