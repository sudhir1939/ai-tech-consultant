# Task 3 eval: Meeting to Scope

Run on 2026-12-12 with `gemini-3.5-flash-lite` (temperature 0), the real prompts and the real Task 1
API. 34 cases were labeled and committed (aed8c2b) before any run: 24 for development, 10 held back.
Three more were added later and are counted separately.

**All transcripts are synthetic and short**, except one of about 5,000 words. They were written by
the same AI that helped write the prompts, so real meetings will probably score lower.

Each stage is tested alone, and plain code does the grading. The reviewer and the proposal writer are not graded.

## Results

| Stage | What passes | Dev | Held back (run once) |
|---|---|---|---|
| Meetings | every request found, none invented, dropped wishes left out | 9 of 9 | 2 of 3 |
| Follow-ups | right change on the right item, others untouched | 4 of 5 | 3 of 3 |
| Product check | setting, custom or service; right help article | 9 of 10 | 4 of 4 |
| **Total** | | **22 of 24 (92%)** | **9 of 10 (90%)** |

The product stage ran twice on dev, because the runner did not save it before it was stopped. The
first run scored 9 of 10 and the second 10 of 10. The table shows the first; the saved file holds the
second. The runner now saves this stage (68185ed).

## Two models on the follow-ups (all 8 cases)

| | flash-lite | flash |
|---|---|---|
| Passed | 7 of 8 | 7 of 8 |
| Failed | F05 | F04 |
| Average tokens in / out | about 1,590 / 510 | 1,588 / 550 |
| Free requests per day | 500 | 20 |

Eight cases cannot show a small difference. We use flash-lite: the score is the same, and one full run
needs 6 to 9 requests, so flash would allow only 2 or 3 runs per day. Times are not compared, because
the two runs waited a different time between requests. Claude is not tested yet (no key).

## Every failure

- **M11 (held back), a real mistake:** "The payments work fine, please do not change anything" became a
  work item. See the next section.
- **F05 (flash-lite):** "also search by language" became a new item instead of a change to the search. The
  label and the prompt disagree here: the prompt says an addition that can be quoted alone is new. It
  is quoted as extra work either way. Not changed.
- **P06, first run only:** the cookie banner was called "setting + custom"; the second run said
  "setting". The same input can give a different verdict, even at temperature 0.
- **F04 (flash):** it asked again for the logo file that the client had just promised to send.

## The fix for M11

Three new cases about things that must stay as they are (M13 to M15) were written first. The old prompt
passed all three, so the mistake is occasional. `consultant_v3` adds one rule: what stays untouched is
listed as "stays as it is", unless keeping it needs work.

With v3, M11 passes, and so do the 9 dev meetings and M13. **M14 and M15 are not graded with v3**: the
daily quota ran out. M11 was seen before the fix, so it no longer counts as held back, and the 90%
above is the score of v2.

## How stable are the hours?

The same five items were estimated three times in a different order. The total was 20.5, 20.5 and 23.5
hours (14% spread). Settings did not move. Custom work moved by 14% to 24% per item. This measures
stability, not whether the hours are right: for that we need real projects. That is why a person must
approve the hours.

## Also found

When Task 3 asked Task 1 something the help center does not cover, the answer said it "has been passed
to a human expert", although no task had been opened. Task 1 now says so only when it is true.

## Finish the open cases

```powershell
python -m scoper.evaluation --resume evaluation/results/all_gemini-3.5-flash-lite_2026-12-12T16-11-38.json --only M14,M15
```
