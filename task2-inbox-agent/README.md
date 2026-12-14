# Task 2: Inbox Agent (TypeScript, strict)

Drafts replies to customer emails using the Knowledge Brain API (Task 1), lets a human approve,
edit, reject or send to an expert, learns writing rules from the edits, and lets a kind of email
send itself only after 20 unchanged drafts in a row.

## Run

```powershell
cd task2-inbox-agent
npm install
npm start            # review app: http://127.0.0.1:8002  (start the Knowledge Brain on :8001 first)
npm test             # 54 offline tests (fake model, fake Knowledge Brain)
npm run typecheck    # tsc strict
npm run cli -- draft E001    # draft one test email in the terminal
```

Settings come from the repo-root `.env`: `LLM_PROVIDER` (gemini | anthropic), `KB_URL`,
`INBOX_AUTONOMY_THRESHOLD` (default 20), `INBOX_SPOT_CHECK_EVERY` (default 5).

## Flow for one email

1. **Classify**: category, risk, the product question (model + a keyword safety net for refund / hacked / lawyer...).
2. **Knowledge**: ask Task 1's `POST /query` (only for kinds that need product facts). If it is down, **no draft**.
3. **Draft**: from the knowledge + category guidance + active learned rules (`prompts/draft_v2.md`).
4. **Guard**: plain code blocks prices, refund promises, compensation, deadlines, guarantees, passwords, unknown links.
5. **Route**: `review`, `auto_sent` or `spot_check` (see `src/learning/autonomy.ts`).

## Autonomy rule (exact definitions)

- Same kind = same category. Unchanged = sent with identical text (spacing ignored).
- Any edit, reject, "needs expert" or "no reply" resets the count to 0. A new prompt or rules version starts a new count.
- Refunds, complaints, quotes, project requests, account security and "other" are **never** autonomous.
- Even when autonomous, a flagged email (high risk, guard issue, missing knowledge) goes to a human.
- Every 5th autonomous email is a spot check; if the human changes it, autonomy is switched off.

## Learning from edits

"What it learned" page → older edits teach, the newest third is held back. New rules are switched on only if
redrafts get closer (word similarity) to what humans sent, with no new guard issues. Every version is
kept; any version can be switched back on (rollback).

## Sending

Simulated: "sent" = a row in the outbox table. `outbox.email_id` is UNIQUE, so nothing is ever sent twice.

## Data

`data/emails.jsonl`: 54 hand-written, labeled emails in 10 categories; 10 are held out (`split: holdout`)
and only used for the final eval. `data/inbox.db` is created on first run (git-ignored).

## Eval

`npm run eval -- --split dev`. Results and every failure: [evaluation/findings.md](evaluation/findings.md).
