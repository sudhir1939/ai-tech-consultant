"""SQLite storage. One file (data/kb.db), no server to install.

Tables:
  pages     - every URL from the sitemap and its crawl status (the "manifest").
              This is what makes the crawl resumable: progress is saved per page.
  articles  - the clean, parsed article (title, category, folder, text).
  images    - screenshots inside articles, with the text around them.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    url          TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,              -- article | folder | category | other
    article_id   TEXT,                       -- e.g. 5000558373 (articles only)
    lastmod      TEXT,                       -- from the sitemap
    status       TEXT NOT NULL DEFAULT 'pending',
                 -- pending | done | failed | gone | removed | skipped (not an article)
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    content_hash TEXT,                       -- hash of the parsed article
    fetched_at   TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL               -- last sitemap run that listed it
);
CREATE INDEX IF NOT EXISTS idx_pages_status ON pages(status, kind);

CREATE TABLE IF NOT EXISTS articles (
    article_id   TEXT PRIMARY KEY,
    url          TEXT NOT NULL,
    title        TEXT NOT NULL,
    category     TEXT,
    folder       TEXT,
    body_text    TEXT NOT NULL,              -- markdown-like text with [IMAGE n] markers
    content_hash TEXT NOT NULL,
    lastmod      TEXT,
    ingested_at  TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1  -- 0 = removed from help center
);

CREATE TABLE IF NOT EXISTS images (
    article_id     TEXT NOT NULL,
    position       INTEGER NOT NULL,         -- 1st, 2nd, ... image in the article
    src            TEXT NOT NULL,
    alt            TEXT,
    section        TEXT,                     -- heading the image sits under
    context_before TEXT,
    context_after  TEXT,
    description    TEXT,                     -- filled later by the vision model
    PRIMARY KEY (article_id, position)
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # timeout: wait up to 30 s if another process (e.g. a running crawl) is writing.
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")  # safer if the program is stopped mid-write
    conn.executescript(SCHEMA)
    return conn
