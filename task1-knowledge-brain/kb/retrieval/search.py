"""Find the chunks most likely to answer a question.

Three methods, compared on real questions in the evals:
  keyword - SQLite FTS5 with BM25 ranking. Great for exact words ("SendGrid", "cPanel").
  vector  - cosine similarity of embeddings. Great for different wording
            ("get money back" vs "refund").
  hybrid  - both lists merged with Reciprocal Rank Fusion (RRF): each chunk scores
            1/(60 + rank) in each list, and scores are added. Simple, no tuning,
            and a chunk ranked well by both methods rises to the top.

Only chunks from active (not removed) articles are ever returned.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from .index import embed_query, ensure_schema

RRF_K = 60
CANDIDATES = 30  # how many results each method contributes before fusion


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    article_id: str
    title: str
    url: str
    section: str
    text: str
    image_positions: tuple[int, ...]
    score: float


class Searcher:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        ensure_schema(conn)
        self.reload()

    def reload(self) -> None:
        """Load all vectors into memory. A few thousand x 384 floats is only a few MB."""
        rows = list(
            self.conn.execute(
                "SELECT v.chunk_id, v.vector FROM chunk_vectors v"
                " JOIN chunks c USING(chunk_id) JOIN articles a USING(article_id)"
                " WHERE a.active=1"
            )
        )
        self._ids = [r[0] for r in rows]
        self._matrix = (
            np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
            if rows
            else np.zeros((0, 384), dtype=np.float32)
        )

    def search(self, query: str, method: str = "vector", k: int = 8) -> list[SearchHit]:
        # Default is "vector": best in our eval (hit@5 92% vs hybrid 83%, keyword 58%)
        # and fastest. See evaluation/retrieval_findings.md.
        if method == "keyword":
            ranked = self._keyword(query, k)
        elif method == "vector":
            ranked = self._vector(query, k)
        elif method == "hybrid":
            ranked = _rrf([self._keyword(query, CANDIDATES), self._vector(query, CANDIDATES)])[:k]
        else:
            raise ValueError(f"Unknown search method: {method}")
        return self._hydrate(ranked)

    def _keyword(self, query: str, k: int) -> list[tuple[str, float]]:
        fts_query = _to_fts_query(query)
        if not fts_query:
            return []
        rows = self.conn.execute(
            "SELECT f.chunk_id, bm25(chunks_fts) AS rank FROM chunks_fts f"
            " JOIN chunks c ON c.chunk_id = f.chunk_id JOIN articles a ON a.article_id = c.article_id"
            " WHERE chunks_fts MATCH ? AND a.active=1 ORDER BY rank LIMIT ?",
            (fts_query, k),
        )
        return [(r[0], -float(r[1])) for r in rows]  # bm25: lower is better, so flip sign

    def _vector(self, query: str, k: int) -> list[tuple[str, float]]:
        if not self._ids:
            return []
        scores = self._matrix @ embed_query(query)
        top = np.argsort(-scores)[:k]
        return [(self._ids[i], float(scores[i])) for i in top]

    def _hydrate(self, ranked: list[tuple[str, float]]) -> list[SearchHit]:
        hits: list[SearchHit] = []
        for chunk_id, score in ranked:
            row = self.conn.execute(
                "SELECT c.chunk_id, c.article_id, a.title, a.url, c.section, c.text, c.image_positions"
                " FROM chunks c JOIN articles a USING(article_id) WHERE c.chunk_id=? AND a.active=1",
                (chunk_id,),
            ).fetchone()
            if row:
                hits.append(
                    SearchHit(
                        row["chunk_id"], row["article_id"], row["title"], row["url"], row["section"],
                        row["text"], tuple(json.loads(row["image_positions"])), score,
                    )
                )
        return hits


STOPWORDS = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "for", "is", "are", "be", "do", "does",
    "i", "my", "me", "we", "our", "you", "your", "it", "this", "that", "how", "what", "can", "with",
    "from", "at", "by", "as", "if", "there", "where", "which", "when", "why", "will", "should",
}


def _to_fts_query(text: str) -> str:
    """Turn a free-text question into a safe FTS5 query: words joined with OR.

    Quoting every word means user input can never break the query syntax.
    """
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS and len(w) > 1]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


def _rrf(lists: list[list[tuple[str, float]]]) -> list[tuple[str, float]]:
    scores: dict[str, float] = {}
    for ranked in lists:
        for rank, (chunk_id, _) in enumerate(ranked, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
