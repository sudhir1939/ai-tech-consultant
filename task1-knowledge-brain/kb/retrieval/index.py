"""Build and update the search index.

For every chunk we store:
  - the chunk text (table `chunks`)
  - a keyword index entry (SQLite FTS5 table `chunks_fts`) for exact-word search
  - an embedding vector (table `chunk_vectors`) for meaning-based search

Embeddings come from a small local model (BAAI/bge-small-en-v1.5 via fastembed):
free, offline, no API key. It is downloaded once (~130 MB) on first use.

Only articles that changed are re-indexed. "Changed" means the article text OR
one of its screenshot descriptions changed, tracked by `source_hash`.
Removed articles have their chunks deleted, so they cannot appear in answers.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np

from .chunker import ArticleForChunking, Chunk, chunk_article

if TYPE_CHECKING:
    from fastembed import TextEmbedding

EMBED_MODEL = "BAAI/bge-small-en-v1.5"

INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id     TEXT PRIMARY KEY,
    article_id   TEXT NOT NULL,
    position     INTEGER NOT NULL,
    section      TEXT NOT NULL,
    text         TEXT NOT NULL,
    embed_text   TEXT NOT NULL,
    image_positions TEXT NOT NULL      -- JSON list, e.g. [1, 2]
);
CREATE INDEX IF NOT EXISTS idx_chunks_article ON chunks(article_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED, embed_text, tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id TEXT PRIMARY KEY,
    vector   BLOB NOT NULL              -- float32 array, length 384, normalised
);

CREATE TABLE IF NOT EXISTS index_state (
    article_id  TEXT PRIMARY KEY,
    source_hash TEXT NOT NULL,          -- what we indexed last time
    strategy    TEXT NOT NULL,
    embed_model TEXT NOT NULL
);
"""


@dataclass
class IndexReport:
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    chunks_written: int = 0

    def summary(self) -> str:
        return (
            f"indexed={self.indexed} unchanged={self.unchanged} "
            f"removed={self.removed} chunks_written={self.chunks_written}"
        )


@lru_cache(maxsize=1)
def get_embedder() -> TextEmbedding:
    from fastembed import TextEmbedding

    return TextEmbedding(EMBED_MODEL)


def embed_passages(texts: list[str]) -> np.ndarray:
    vectors = np.array(list(get_embedder().passage_embed(texts)), dtype=np.float32)
    return _normalise(vectors)


def embed_query(text: str) -> np.ndarray:
    vector = np.array(list(get_embedder().query_embed([text]))[0], dtype=np.float32)
    return _normalise(vector[None, :])[0]


def _normalise(v: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(v, axis=1, keepdims=True)
    return v / np.where(norms == 0, 1, norms)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(INDEX_SCHEMA)


def _load_article(conn: sqlite3.Connection, article_id: str) -> tuple[ArticleForChunking, str]:
    art = conn.execute(
        "SELECT article_id, title, category, folder, body_text, content_hash FROM articles"
        " WHERE article_id=?",
        (article_id,),
    ).fetchone()
    descriptions = {
        row["position"]: row["description"]
        for row in conn.execute(
            "SELECT position, description FROM images WHERE article_id=? AND description IS NOT NULL",
            (article_id,),
        )
    }
    source_hash = hashlib.sha256(
        (art["content_hash"] + json.dumps(descriptions, sort_keys=True)).encode()
    ).hexdigest()
    return (
        ArticleForChunking(
            art["article_id"], art["title"], art["category"], art["folder"], art["body_text"],
            descriptions,
        ),
        source_hash,
    )


def _delete_article_chunks(conn: sqlite3.Connection, article_id: str) -> None:
    ids = [r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE article_id=?", (article_id,))]
    conn.executemany("DELETE FROM chunks_fts WHERE chunk_id=?", [(i,) for i in ids])
    conn.executemany("DELETE FROM chunk_vectors WHERE chunk_id=?", [(i,) for i in ids])
    conn.execute("DELETE FROM chunks WHERE article_id=?", (article_id,))


def _write_chunks(conn: sqlite3.Connection, chunks: list[Chunk], vectors: np.ndarray) -> None:
    conn.executemany(
        "INSERT INTO chunks (chunk_id, article_id, position, section, text, embed_text,"
        " image_positions) VALUES (?,?,?,?,?,?,?)",
        [
            (c.chunk_id, c.article_id, c.position, c.section, c.text, c.embed_text,
             json.dumps(list(c.image_positions)))
            for c in chunks
        ],
    )
    conn.executemany(
        "INSERT INTO chunks_fts (chunk_id, embed_text) VALUES (?, ?)",
        [(c.chunk_id, c.embed_text) for c in chunks],
    )
    conn.executemany(
        "INSERT INTO chunk_vectors (chunk_id, vector) VALUES (?, ?)",
        [(c.chunk_id, v.astype(np.float32).tobytes()) for c, v in zip(chunks, vectors, strict=True)],
    )


def refresh_index(
    conn: sqlite3.Connection, strategy: str = "heading", force: bool = False
) -> IndexReport:
    """Bring the index in line with the articles table. Safe to run any time."""
    ensure_schema(conn)
    report = IndexReport()

    # 1. Removed articles: delete their chunks.
    gone = [
        r[0]
        for r in conn.execute(
            "SELECT s.article_id FROM index_state s LEFT JOIN articles a USING(article_id)"
            " WHERE a.article_id IS NULL OR a.active=0"
        )
    ]
    with conn:
        for article_id in gone:
            _delete_article_chunks(conn, article_id)
            conn.execute("DELETE FROM index_state WHERE article_id=?", (article_id,))
    report.removed = len(gone)

    # 2. New or changed articles: re-chunk and re-embed.
    state = {
        r["article_id"]: r
        for r in conn.execute("SELECT article_id, source_hash, strategy, embed_model FROM index_state")
    }
    active_ids = [r[0] for r in conn.execute("SELECT article_id FROM articles WHERE active=1")]
    for article_id in active_ids:
        article, source_hash = _load_article(conn, article_id)
        old = state.get(article_id)
        if (
            not force
            and old is not None
            and old["source_hash"] == source_hash
            and old["strategy"] == strategy
            and old["embed_model"] == EMBED_MODEL
        ):
            report.unchanged += 1
            continue
        chunks = chunk_article(article, strategy)
        vectors = embed_passages([c.embed_text for c in chunks]) if chunks else np.zeros((0, 384))
        with conn:  # all of one article's chunks are replaced together, or not at all
            _delete_article_chunks(conn, article_id)
            _write_chunks(conn, chunks, vectors)
            conn.execute(
                "INSERT OR REPLACE INTO index_state (article_id, source_hash, strategy, embed_model)"
                " VALUES (?,?,?,?)",
                (article_id, source_hash, strategy, EMBED_MODEL),
            )
        report.indexed += 1
        report.chunks_written += len(chunks)
    return report
