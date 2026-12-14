# Design

## 1. The problem

A change to a small company's website used to cost about $2,000. With AI tools it sells for about $200. To earn
the same, a software company must serve ten times more clients with the same people.

Writing code is no longer what stops them. Three other jobs do:

- **Knowing the product.** The answer is usually in the help center, but nobody finds it quickly.
- **Answering email.** Every reply needs the facts, the right tone, and someone who remembers the case.
- **Turning a meeting into an offer.** Clients speak loosely. Requests get lost, and extra work is done for free.

These jobs share one risk: **a confident wrong answer is worse than a slow one.** A promised refund, an
invented feature or a forgotten request costs real money. So the rule for the whole system is: the AI
prepares, plain code checks, and a person decides where money or trust is at stake.

## 2. How the parts connect

```mermaid
flowchart LR
  HC[Public help center] -->|daily: new, changed, removed| KB
  subgraph T1[Task 1: Knowledge Brain, Python]
    KB[(Articles, screenshots, search index)] --> Q[POST /query: answer + sources]
    EX[Expert queue] -->|approved answer| KB
    Q -->|not covered| EX
  end
  subgraph T2[Task 2: Inbox Agent, TypeScript]
    E[Email] --> C[Classify] --> D[Draft] --> G[Guard: plain code] --> H{Person}
    H -->|edits teach rules| D
  end
  subgraph T3[Task 3: Meeting to Scope, Python]
    M[Transcript] --> R[Reader] --> S[Consultant or Change analyst] --> P[Product checker] --> ES[Estimator] --> SR[Senior reviewer] --> W[Proposal writer] --> A{Person}
    A -->|corrected hours teach| ES
  end
  C -->|product question| Q
  P -->|is this already a setting?| Q
  H -->|needs an expert| EX
  A -->|approved only| CL[Client page]
```

Tasks 2 and 3 contain no product knowledge. If the Knowledge Brain is down, the Inbox Agent writes no
draft and Meeting to Scope pauses. Neither guesses.

To use another company's help center, change the sitemap address. The page reader is written for
Freshdesk help centers, so another help desk product needs a new reader. The email rules and prompts
name the product and would need new wording.

## 3. What I built, and why

### Task 1: Knowledge Brain

| Feature | Why |
|---|---|
| Two downloads at a time with a one-second pause; every page is saved at once | The help center is someone else's server. A stopped run continues where it was. |
| Daily comparison with the sitemap | Only changed pages are read again. A removed page disappears from answers. |
| Screenshots described in words | Some answers exist only in a picture. |
| Every answer needs a source, checked by code | An answer without a valid source is blocked. |
| "Not covered" creates a task for an expert | The expert answers once, and the answer becomes searchable. |
| Expert answers are "general" or "customer-specific" | One customer's private case must never appear in another customer's answer. |
| Removal notices always come along | See section 6. This fixed the most dangerous wrong answer. |

### Task 2: Inbox Agent

| Feature | Why |
|---|---|
| Ten kinds of email, each with its own rules | The kind decides the risk, the facts needed, and whether it may ever be sent alone. |
| A guard in plain code | It stops prices, refund promises, deadlines and unknown links, whatever the model writes. |
| Refunds, complaints, quotes, projects and security are never automatic | One wrong reply there costs more than all the time saved. |
| Rules learned from edits are tested first | New rules are used only if drafts get closer to what people really sent. Any version can be restored. |
| No email is sent twice | The database refuses a second reply to the same email. |

**How it earns freedom.** "The same kind" means the same category. "Without changing" means the text was
sent as written; only spacing is ignored. After 20 in a row, that category may go out alone. It loses
this when a person changes, rejects or escalates a draft, or when prompts or rules change, because 20
approvals of the old behaviour prove nothing about the new one. Every fifth automatic email is still
shown to a person. If they change it, automatic sending stops at once.

### Task 3: Meeting to Scope

Six agents work on each meeting, and each has one job. The Change analyst replaces the Consultant when
an approved scope exists. Agents do not chat with each other: a pipeline passes checked data from one to the
next, so a mistake can be traced to one agent.

| Feature | Why |
|---|---|
| Every request gets an id and must end in an item or under "not included" | Lost requests are how companies lose money. |
| Each quote is looked up in the transcript | It shows whether the client really said it. |
| The Product checker asks Task 1 | A setting takes about an hour; custom code can take ten. |
| Follow-ups copy untouched items exactly | An agreed item must not change its hours by accident. |
| Extra work is never reduced by savings | Otherwise a removed item would hide new work. |
| Long transcripts are read in overlapping parts | A request on the border between two parts is not lost. |
| The reviewer can send estimates back once | It catches large mistakes without an endless loop. |

**Needs nobody asked for.** A client's budget and remarks are shown to the reviewer, but never appear in
the proposal. Warnings must be ticked as read before approval. "Please do not touch the payments" is
recorded, but not billed. The client link does not exist before a named person approves.

## 4. What I left out, and why

| Left out | Reason |
|---|---|
| Keyword and combined search | Measured: 58% and 83% found in the top five, against 92% for search by meaning. |
| A second ranking model | Measured: no better, and 2.4 seconds slower per question. |
| A separate vector database | About 8,000 sections fit in memory, and a search takes about 46 ms. |
| Sending real email | A test system must not be able to write to real people. "Sent" is a row in a table. |
| An AI-made price | The AI estimates hours. A person types the hourly rate. |
| JavaScript in the pages | Tasks 1 and 3 should contain one language. Plain HTML was enough. |
| MCP server | A documented web API serves both languages. MCP would be a second way to do the same. |
| Logins and user roles | Everything runs on one computer. It is needed before real use. |

## 5. Model choice

**Claude is meant to be at the center, but it has not been tested.** I had no Claude key, so everything was built and
measured on Google's free tier. All three tasks can switch to Claude with one line in `.env`, and the
same evals then compare it. Until that is done, I can't claim that Claude is better or worse here.

The current choice is `gemini-3.5-flash-lite`. The reasons and numbers are in [EVALS.md](EVALS.md).

- **One small model for all text work.** The larger model was not better in the cases we could run. It
  allows only 20 free requests per day and was often overloaded.
- **Search runs on the computer itself** (`bge-small`), so searching costs nothing and needs no key.
- **No model for things code can do:** totals, prices, quotes, sources, approval and sending rules.
- **Each Task 3 agent can have its own model**, so a stronger one can be used only where it pays.

Prompts are numbered files. Each result stores the version that made it, and old versions stay, so a
change can be compared and undone. Model replies must match a fixed structure. If not, the model gets
one more try with the exact error.

## 6. What breaks

- **Search cuts articles into sections.** The question "Can I forward email to Gmail?" got a "yes",
  although the feature was removed in 2024. The notice stood in another section, which the model never
  saw. A better prompt did not help. Now such notices always come with their article. Other facts split
  across sections can still be missed.
- **The daily update has run only once for real.** That first run, on 14 December, showed a bug: the help center
  had written its dates in another time zone, so every page looked changed. Now the moment is compared, not
  the text. The update needs the app to be running at 3 a.m.
- **Most screenshots are not described yet.** 468 of 6,313 are. The free limit is 500 requests per day. Answers that exist only in the others are not found.
- **Hours move between runs.** The same work was estimated at 20.5 and 23.5 hours. A person must check them.
- **The test meetings are invented.** The samples in this repo were written by AI. Real speech will be
  messier.
- **Learning is tested with invented edits only.** The mechanism works in automatic tests, but there are
  not enough real edits yet to show that drafts improve.
- **The free tier fails under load.** "Overloaded" replies and used-up limits happened in every eval. The
  apps stop, say why, and continue later.
- **The pages have no login.** They must not be put on the internet as they are.

## 7. What I would build next

1. Run all evals on Claude Haiku and Sonnet, then choose a model per agent.
2. Record real client meetings and real hours, and compare them with the estimates.
3. Let support staff use the Inbox Agent for a week, and measure how much they edit each day.
4. Describe the remaining screenshots, starting with the articles people ask about most.
5. Add logins, a real mailbox with a delay before sending, and a reminder when a follow-up is due.
