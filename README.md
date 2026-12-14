# AI Tech Consultant

One system that knows a software product, answers its customers, and turns client meetings into offers.
Built for small software companies, where the slow part is no longer the code but everything around it.

| | What it does | Language |
|---|---|---|
| 1. [Knowledge Brain](task1-knowledge-brain/README.md) | Reads a public help center, answers with sources, and says so when it does not know | Python |
| 2. [Inbox Agent](task2-inbox-agent/README.md) | Drafts email replies, learns from edits, and earns the right to send alone | TypeScript |
| 3. [Meeting to Scope](task3-meeting-to-scope/README.md) | Turns a meeting into a scope, hours and a proposal, and shows what the next meeting changes | Python |

Tasks 2 and 3 get every product fact from Task 1 through its API.

## Run everything with one command

You need Python 3.11+, Node.js 22+ and one model key (Google Gemini or Anthropic Claude).

1. Copy `.env.example` to `.env` and put your key in it.
2. Run:

```powershell
python start.py
```

3. Open http://localhost:8001, http://localhost:8002 and http://localhost:8003. Ctrl+C stops everything.

The first start installs about 200 MB of packages. Then the empty Knowledge Brain reads 1,560 help pages,
slowly on purpose, and builds its search index. Together that takes about 45 minutes after the
installation. The articles are not in this repo, because they belong to the software company.

## Try it in five minutes

1. **Knowledge Brain:** click "Can my website sell gift cards?". The help center does not cover it, so it
   says so and creates a question for a human expert.
2. **Inbox Agent:** press "Write a test email yourself" and ask for a refund. It promises nothing.
   No real email is ever sent.
3. **Meeting to Scope:** fill the form with the example meeting and watch the agents work.

## Tests and evals

```powershell
cd task1-knowledge-brain; ..\.venv\Scripts\python.exe -m pytest -q
cd task2-inbox-agent; npm test
cd task3-meeting-to-scope; ..\.venv\Scripts\python.exe -m pytest -q
```

## More

[DESIGN.md](DESIGN.md): why it is built this way. [EVALS.md](EVALS.md): what was measured, with all
failures. [AI_LOG.md](AI_LOG.md): how AI was used to build it.
