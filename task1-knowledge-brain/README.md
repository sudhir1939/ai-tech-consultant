# Task 1 — Knowledge Brain

Reads the Brilliant Directories help center, keeps it fresh, and (next) answers questions with sources.

## Run (from this folder, in PowerShell)

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
..\.venv\Scripts\python.exe -m kb.cli sync              # read sitemap, find new/changed/removed pages
..\.venv\Scripts\python.exe -m kb.cli crawl --limit 20  # download + parse 20 pending articles
..\.venv\Scripts\python.exe -m kb.cli status            # progress report
..\.venv\Scripts\python.exe -m kb.cli show 12000001965  # print one parsed article
..\.venv\Scripts\python.exe -m pytest -q                # tests (no internet needed)
```

Data is stored in `data/kb.db` (SQLite) and `data/raw/` (downloaded pages). Both are git-ignored.

## How ingestion works

1. **sync** compares the sitemap with the saved page list: new and changed articles become `pending`,
   pages missing from the sitemap become `removed` and their article is hidden from answers.
2. **crawl** downloads `pending` articles, 2 at a time with a 1 s pause, retries temporary errors
   (1 s, 2 s, 4 s), never retries 404s, respects robots.txt, and saves each page's result immediately,
   so a stopped crawl continues where it left off.
3. **parse** keeps only the article body: headings, lists, tables, and each screenshot with its
   heading and surrounding text. A content hash means unchanged articles are never rewritten.

Settings (speed, model, etc.) live in `kb/config.py` and can be overridden in the root `.env`.

## Status

- [x] Sitemap sync, polite resumable crawler, article + image parser (tested on 20 live pages)
- [ ] Image descriptions with a vision model
- [ ] Chunking, embeddings, hybrid search
- [ ] Question answering with citations, escalation to a human
- [ ] API (FastAPI) and chat screen
- [ ] Daily scheduled sync
