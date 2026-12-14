# Task 1 — Knowledge Brain

Reads the Brilliant Directories help center, keeps it fresh, and answers questions with sources.

## Start the server (from this folder, in PowerShell)

```powershell
..\.venv\Scripts\python.exe -m kb.api
```

- Web pages: http://127.0.0.1:8001/ (Ask), `/experts` (expert queue), `/status` (freshness, "Update now")
- API docs: http://127.0.0.1:8001/docs. Endpoints: `POST /query`, `GET/POST /escalations`,
  `POST /escalations/{id}/resolve`, `POST /escalations/{id}/dismiss`, `POST /ingestion/run`,
  `GET /ingestion/status`, `GET /health`
- Every error is `{"error": {"code", "message", "request_id"}}`. If `KB_API_KEY` is set in `.env`,
  API calls need the `X-API-Key` header (`/health` and the web pages stay open; run locally only).
- While the server runs, it updates itself every day at `KB_DAILY_UPDATE_HOUR` (default 3 = 03:00).

## Command line (from this folder, in PowerShell)

```powershell
..\.venv\Scripts\python.exe -m kb.cli update             # one full update: sync, crawl, describe, index
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
..\.venv\Scripts\python.exe -m kb.cli sync              # read sitemap, find new/changed/removed pages
..\.venv\Scripts\python.exe -m kb.cli crawl --limit 20  # download + parse 20 pending articles
..\.venv\Scripts\python.exe -m kb.cli status            # progress report
..\.venv\Scripts\python.exe -m kb.cli show 12000001965  # print one parsed article
..\.venv\Scripts\python.exe -m kb.cli describe --limit 50   # describe screenshots (vision model)
..\.venv\Scripts\python.exe -m kb.cli index             # chunk + embed new/changed articles
..\.venv\Scripts\python.exe -m kb.cli search "how do I get a refund" --method hybrid
..\.venv\Scripts\python.exe -m kb.evaluation.retrieval_eval   # compare keyword / vector / hybrid
..\.venv\Scripts\python.exe -m kb.cli ask "How do I block an IP address?"   # answer with sources
..\.venv\Scripts\python.exe -m kb.cli escalations                        # questions waiting for an expert
..\.venv\Scripts\python.exe -m kb.cli resolve 2 "Expert answer text" --scope general
..\.venv\Scripts\python.exe -m pytest -q                # tests (no internet needed)
```

The first full `index` takes ~20 minutes on a laptop CPU (local embedding model). After that only
changed articles are re-indexed.

Data is stored in `data/kb.db` (SQLite) and `data/raw/` (downloaded pages). Both are git-ignored.

## How ingestion works

1. **sync** compares the sitemap with the saved page list: new and changed articles become `pending`,
   pages missing from the sitemap become `removed` and their article is hidden from answers.
2. **crawl** downloads `pending` articles, 2 at a time with a 1 s pause, retries temporary errors
   (1 s, 2 s, 4 s), never retries 404s, respects robots.txt, and saves each page's result immediately,
   so a stopped crawl continues where it left off.
3. **parse** keeps only the article body: headings, lists, tables, and each screenshot with its
   heading and surrounding text. A content hash means unchanged articles are never rewritten.
4. **index** splits each article at its headings, adds title/section/topic to every chunk, replaces
   screenshot markers with their descriptions, and stores a keyword index (SQLite FTS5) plus a
   meaning vector (local `bge-small` model). Removed articles lose their chunks.

Settings (speed, model, etc.) live in `kb/config.py` and can be overridden in the root `.env`.

## Answers

- Search returns the 8 closest sections. Below a relevance of 0.60 the model is not asked at all.
- Sections that say a feature was removed always come along with their article (`add_notices`).
- The prompt is `kb/prompts/answer_v2.md`. Replies must be valid JSON (one retry) and cite a real source.
- Not answered: an expert task opens. The expert's answer is versioned, general or customer-specific,
  and can have an end date.

## Evals

Results and every failure: [answers](evaluation/answer_findings.md), [search](evaluation/retrieval_findings.md).

## Not finished

Screenshot descriptions: run `describe --limit N` to continue. Each one needs one model request.
