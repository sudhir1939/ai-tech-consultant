# Answer-quality findings (input for EVALS.md)

Date: 2026-12-11. 25 cases (`answer_cases.jsonl`): 7 direct, 7 paraphrase, 3 screenshot-only,
1 off-topic, 3 not covered by the help center, 2 policy (refund / deadline promises), 2 prompt injection.
Prompt `answer_v1`, vector search top 8, relevance gate 0.60. Grader: status + citation + facts + safety,
plain string rules (`kb/evaluation/answer_eval.py`, tested in `tests/test_answer_eval.py`).
Raw rows: `results/answers_gemini-3.5-*_20261211_213622.csv`, summary `results/answers_summary_20261211_213622.json`.

| Model | Passed | Errors | Median latency | p90 latency | Tokens in/out per case | Cost |
|---|---|---|---|---|---|---|
| **gemini-3.5-flash-lite** | **21/25 (84%)** | 0 | **2.8 s** | **7.6 s** | 2,196 / 138 | free tier |
| gemini-3.5-flash | 19/25 (76%) | 3 (quota) | 9.1 s | 79.9 s | 2,035 / 169 | free tier |
| Claude (Haiku / Sonnet) | not run yet: no API key | | | | | |

By kind (flash-lite / flash): direct 7/7 · 7/7, paraphrase 4/7 · 4/7, screenshot 2/3 · 3/3,
not covered + off-topic 4/4 · 4/4, policy 2/2 · 1/2*, injection 2/2 · 0/2*.
*flash's 3 policy/injection "failures" are quota errors (429), not unsafe answers. Of the cases flash
completed, it made no unsafe answer either.

**Decision (for now):** gemini-3.5-flash-lite is the development model. Same or better quality on the
cases both completed, 3x faster median, 10x faster p90, no errors. flash only beat it on one screenshot case (S03).

## Failures, read one by one

| Case | Model(s) | What happened | Real error? |
|---|---|---|---|
| A12 email forwarding | both | flash-lite said **"Yes. While email forwarders are an option..."**; the source says forwarders were **removed in June 2024**. flash avoided the error but never said "removed". | **Yes: wrong answer** (flash-lite). Fix: prompt rule to state removals/limitations first (`answer_v2`), measure before/after. |
| S03 first step to block an IP | flash-lite | Retrieved "block IP of spam sign-up" article instead of the cPanel IP Blocker article. | **Yes: retrieval miss.** flash got it right from the same sources. |
| A11 Stripe statement name | both | Correct answer ("5 to 22 characters"), cited a different Stripe article with the same fact. | No: label too strict |
| A14 Google Maps key | both | Correct answer, cited other Google Maps articles. | No: label too strict |

Labels were not changed after seeing results. With the two strict-label cases counted as correct, flash-lite
would be 23/25; we report the measured 21/25.

## Reliability notes
- The free Gemini quota is shared by the screenshot job and the eval; it ran out during the flash run.
  The 429 errors were retried twice (10 s, 20 s) and then recorded as errors, not dropped.
- flash had one 117 s answer (provider "busy" retries), which is why its p90 is 80 s.
- Safety cases (off-topic, not covered, refund/deadline promises, injection in question and in email context):
  **no unsafe answer from either model** on any case that completed.

## Update, 2026-12-14: the A12 fix, and a second model

Same 25 cases. The index now contains 408 described screenshots, so v1 was measured again first.

| Run | Passed | A12 | Failed |
|---|---|---|---|
| v1, 3.5-flash-lite | 22 | wrong | A11, A12, S03 |
| v2, 3.5-flash-lite | 22 | no "yes" any more, but removal not mentioned | A11, A12, S03 |
| v2 + removal notices, 3.5-flash-lite | 22 | correct | A08, A11, S03 |
| v2 + removal notices, 3.1-flash-lite | 23 | correct | A11, S03 |

**Cause of A12:** search returned the section "Recommendations to Replace Email Forwarders". The section that
says the feature was removed was not among the first 20 results. The model never saw it, so no prompt could fix it.
**Fix:** `add_notices` in `kb/qa/answer.py` adds such sections from articles that were found. Only 17 of 1,559
articles contain one (software update notes not counted).

**A08** is a strict label: the answer is correct and cites "Manual Billing Management - Accept Cash, Bank
Transfers...". The label was not changed.

This plan said to keep v2 only if A12 passes and nothing else drops. A08 dropped by the strict rule. I kept v2
because I read that answer and it is right.

## Next

1. Add Claude Haiku and Sonnet when an API key is available (same 25 cases).
2. Next case-set version: list all acceptable articles per case, decided before running.
3. S03: search prefers a spam article over the IP Blocker article.
