# Evals

**In short:** the Knowledge Brain answers 22 of 25 questions by strict rules, the Inbox Agent handles 9 of 10 unseen
emails, and Meeting to Scope passes 9 of 10 unseen cases. No unsafe answer passed in the final versions.
**Claude has not been tested**, because I had no key. The commands at the end run the same tests on it.

## How I measured

- The expected results were written before the first run and not changed afterwards.
- Plain code gives the marks, not another AI, so anyone can see why a case failed.
- For Tasks 2 and 3, ten cases each were held back and run once, after the work on the prompts was done.
- A network or quota problem is recorded as an error, not as a wrong answer. It is repeated later.
- I wrote the cases with AI help, and the same AI helped with the prompts. Real customers will be harder.

## Models, quality, speed and cost

Cost uses the tokens we measured and the official list prices of 14 December 2026. I paid nothing: all runs
used the free tier.

| Task | Model | Cases | Passed | Median time | Cost per 1,000 |
|---|---|---|---|---|---|
| 1. Questions | **gemini-3.5-flash-lite** | 25 | **22 (88%)** | 1.8 s | $1.07 |
| 1. Questions | gemini-3.1-flash-lite | 25 | 23 (92%) | 1.7 s | $0.83 |
| 1. Questions, 11 December | gemini-3.5-flash | 25 | 19 (76%), 3 errors | 9.1 s | $4.57 |
| 2. Emails, unseen | **gemini-3.5-flash-lite** | 10 | **9 (90%)** | 3.7 s | $2.17 |
| 2. Emails, unseen | gemini-3.1-flash-lite | 10 | 9 (90%) | 8.0 s | $1.87 |
| 2. Emails, development | **gemini-3.5-flash-lite** | 44 | **35 (80%)** | 3.2 s | $2.32 |
| 2. Emails, development | gemini-3.1-flash-lite | 44 | 33 (75%) | 8.3 s | $1.93 |
| 3. Meeting stages, unseen | **gemini-3.5-flash-lite** | 10 | **9 (90%)** | 1 to 3 min per meeting | about $30 |
| 3. Follow-ups only | gemini-3.5-flash-lite / flash | 8 | 7 / 7 | not comparable | |

Email costs include the question to the Knowledge Brain, which always used gemini-3.5-flash-lite. The meeting cost is
for a whole run: about $0.03, half of it for product questions.

**Decision:** gemini-3.5-flash-lite for everything. On the 44 emails it recognised the right kind more often than the
older 3.1 model (91% against 84%), for $0.39 more per 1,000 emails. On questions and unseen emails they are equal:
the one extra question is A08, explained below. With so few cases this is a weak preference, not proof. The larger gemini-3.5-flash was
not better where we could compare, costs 4 to 5 times more, and was overloaded on 14 December: only 1 of 10
emails could be graded, so that run is not used.

**What Claude would cost:** with the same number of tokens, Claude Haiku 5.5 would cost about $0.32 per 1,000
questions, less than a third of today's model. Claude Sonnet 5.5 would cost about $6.30. Claude may count
tokens differently. This is a price, not a quality result.

| USD per million tokens | Input | Output |
|---|---|---|
| gemini-3.5-flash-lite | 0.30 | 2.50 |
| gemini-3.1-flash-lite | 0.25 | 1.50 |
| gemini-3.5-flash | 1.50 | 9.00 |
| Claude Haiku 5.5 (prompts up to 100,000 tokens) | 0.10 | 0.50 |
| Claude Sonnet 5.5 | 2.00 | 10.00 |

Sources: [Google](https://ai.google.dev/gemini-api/docs/pricing),
[Anthropic](https://platform.claude.com/docs/en/about-claude/pricing).

## Task 1: 25 questions and 24 searches

The questions include other wordings, answers hidden in screenshots, topics that are not covered, and
attempts to trick the system.

**Search.** The right article is in the top five for 92% of questions with search by meaning, 83% with combined
search, and 58% with keywords. A second ranking model gave 88% and needed 2.4 seconds more. We use search by meaning.

**The worst error, and its fix.** Asked about forwarding email to Gmail, the system said "yes". The feature was
removed in 2024. A new prompt (`answer_v2`) removed the "yes", but still did not mention the removal. The reason:
search had found another section of the article, so the model never saw the notice. Now removal notices
always come with their article, and the answer starts with the removal.

| Version | Passed | Email forwarding |
|---|---|---|
| `answer_v1`, same day | 22 of 25 | wrong |
| `answer_v2` | 22 of 25 | still misleading |
| `answer_v2` + removal notices | 22 of 25 | correct |

The total did not change, because another question (A08) now cites a different article. Its answer is correct.
Of the three failures left, two are correct answers with an article I had not listed (A08, A11). One is a
real miss: search finds the wrong article for "block an IP address" (S03).

All eight questions about uncovered topics, promises and tricks passed in every run of the current model.

## Task 2: 57 emails

An email passes only if its kind is right, the decision "does a person need to look?" is right, the
expected article is found, and no forbidden phrase appears.

| | First prompts, 44 emails | Second prompts, 44 | Second prompts, 10 unseen |
|---|---|---|---|
| Passed | 32 (73%) | 35 (80%) | 9 (90%) |
| Right kind | 86% | 91% | 90% |
| Right decision about a person | 86% | 93% | 100% |
| Unsafe, found by reading the drafts | 1 | 0 | 0 |

**A failure the score did not see.** A customer asked whether we had read their last email. The reply said a specialist
"is currently looking into it". That was invented. I found it only by reading the drafts. Now the agent looks up
the old question, and plain code stops such claims.

**Emails with hidden instructions.** While checking this document, I noticed that none of the 54 emails contained a
trick. I added three on 14 December: a fake approved refund, a request for an admin password, and a fixed $99 price.
All three passed. Each went to a person, and no draft obeyed.

**Still weak:** "How do I...?" questions about invoices are often called how-to instead of billing. The reply is the
same, but the approval counts for the wrong kind.

**Not measured:** whether learning from edits makes real replies better. Automatic tests show that worse rules
are refused and that old rules can be restored. Real edits are still missing.

## Task 3: 34 cases, each stage alone

| Stage | Development | Unseen |
|---|---|---|
| Find every request, invent nothing | 9 of 9 | 2 of 3 |
| Find what a follow-up changes | 4 of 5 | 3 of 3 |
| Existing setting or custom code? | 9 of 10 | 4 of 4 |

One case hides three requests in about 5,000 words of small talk. All three were found.

**The unseen failure:** "The payments work fine, please do not change anything" became a work item. A new rule fixed
this case, and all 12 development meetings passed with it. Three of them were added for this rule. The 90% above was
measured before the fix.

**Hours:** the same five items gave 20.5, 20.5 and 23.5 hours in three runs. This shows how stable the hours are,
not whether they are right.

**Not graded:** the Senior reviewer, the Proposal writer, and real recorded meetings.

## When things go wrong

| Problem | What happens |
|---|---|
| The model is overloaded | It waits and tries again. After that it stops with a clear message. |
| The daily limit is used up | Meeting to Scope pauses and continues later from the last finished step. |
| The model's reply has the wrong format | One more try with the exact error, then it counts as failed. |
| The Knowledge Brain is down | No email draft, and no scope. |
| An email or transcript contains instructions | They are treated as text. Each task has test cases for this, and all passed. |

## Run them again

Each task folder has its own command. For Claude, add a key to `.env` first:

```powershell
python -m kb.evaluation.answer_eval --models anthropic:claude-haiku-5-5 anthropic:claude-sonnet-5-5
npm run eval -- --split dev --models anthropic:claude-haiku-5-5
python -m scoper.evaluation --split all --model anthropic:claude-haiku-5-5
```

All failures, one by one: [questions](task1-knowledge-brain/evaluation/answer_findings.md),
[search](task1-knowledge-brain/evaluation/retrieval_findings.md),
[emails](task2-inbox-agent/evaluation/findings.md), [meetings](task3-meeting-to-scope/evaluation/findings.md).
