# Task 3: Meeting to Scope of Work

Paste a client meeting. A team of agents writes the scope of work, the hours and a proposal. A human
checks it and approves. The next meeting updates the approved scope instead of starting over.

## Run

Task 1 must be running on port 8001. `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY` with
`LLM_PROVIDER=anthropic`) is read from `.env` in the repo root.

```powershell
cd task3-meeting-to-scope
pip install -r requirements.txt
python -m scoper
```

Open http://127.0.0.1:8003. API docs: http://127.0.0.1:8003/docs. Tests: `python -m pytest`.

## The team

| Agent | Gets | Gives |
|---|---|---|
| Reader | a part of the transcript | requests with exact quotes, facts |
| Consultant | all requests | scope items, questions, assumptions |
| Change analyst (follow-up only) | requests + approved scope | new, changed, clarified, removed |
| Product checker | items + Task 1's answers | setting, custom code, or both |
| Estimator | items + lessons from people | tasks with low, likely, high hours |
| Senior reviewer | the whole scope | issues; sends wrong estimates back once |
| Proposal writer | items | client wording, without numbers |

Agents do not talk to each other. `scoper/pipeline.py` hands each one what it needs.

## What plain code does, not AI

- **Nothing gets lost:** every request has an id and must end up in an item or in "not included".
- **No invented quotes:** each quote is looked up in the transcript.
- **No invented features:** "the product can do this" needs a help-center source.
- **Unchanged items stay unchanged:** a follow-up copies them from the approved version.
- **Extra work:** new items plus the growth of changed items. Savings never hide it.
- **Totals and prices:** the hourly rate is typed in by a human.
- **Approval:** the client link exists only after a named person approves. An approved version cannot
  be changed, not even in the database.

## Long meetings and failures

- Transcripts are cut into parts of at most 1,200 words that overlap by 4 turns.
- Every finished step is saved. If the model's quota or Task 1 fails, the run pauses, and "Continue"
  goes on from that step. It never guesses.

## Learning

When a person corrects hours and the version is approved, the Estimator sees the correction next
time. The Learning page shows how far people still move its hours, and each lesson can be switched off.

## Samples

The transcripts in `samples/` are **synthetic**: written for development, not recorded meetings.

## Eval

```powershell
python -m scoper.evaluation --split dev
```

Results and every failure: [evaluation/findings.md](evaluation/findings.md).
