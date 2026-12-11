"""Tests for chunking and search. The embedding model is replaced by a tiny fake,
so tests run in a second and need no download."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from kb.db import connect
from kb.retrieval import index as index_mod
from kb.retrieval import search as search_mod
from kb.retrieval.chunker import MAX_CHARS, ArticleForChunking, chunk_article
from kb.retrieval.search import Searcher, _rrf, _to_fts_query

VOCAB = ["refund", "payment", "stripe", "logo", "upload", "email", "smtp", "removed"]


def fake_embed(texts: list[str]) -> np.ndarray:
    """Bag-of-words vector over a tiny vocabulary: enough to test ranking logic."""
    v = np.array([[t.lower().count(w) for w in VOCAB] for t in texts], dtype=np.float32) + 0.01
    return v / np.linalg.norm(v, axis=1, keepdims=True)


@pytest.fixture
def conn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(index_mod, "embed_passages", fake_embed)
    monkeypatch.setattr(search_mod, "embed_query", lambda q: fake_embed([q])[0])
    c = connect(tmp_path / "kb.db")
    articles = [
        ("1", "Refund a payment", "Billing", "Stripe", "## Issue a refund\n\nOpen Stripe and refund the payment. " * 8),
        ("2", "Change your logo", "Design", "Branding", "## Upload a logo\n\nGo to Design Settings and upload the logo file. " * 8),
        ("3", "SMTP email setup", "Emails", "SMTP", "## Configure SMTP\n\nEnter your email SMTP host and port. " * 8),
    ]
    for aid, title, cat, folder, body in articles:
        c.execute(
            "INSERT INTO articles (article_id, url, title, category, folder, body_text, content_hash,"
            " ingested_at, active) VALUES (?,?,?,?,?,?,?, 'now', 1)",
            (aid, f"https://help.example.com/{aid}", title, cat, folder, body, f"h{aid}"),
        )
    c.commit()
    index_mod.refresh_index(c)
    return c


def test_heading_chunks_keep_section_and_metadata() -> None:
    body = "Intro text " * 30 + "\n\n## Step one\n\n" + "Do this. " * 40 + "\n\n## Short\n\nNote.\n\n## Step two\n\n" + "Then that. " * 40
    art = ArticleForChunking("9", "Guide", "Cat", "Folder", body)
    chunks = chunk_article(art)
    assert [c.section for c in chunks] == ["Guide", "Step one", "Short"]
    assert "## Step two" in chunks[2].text  # tiny "Short" section merged with the next one
    assert all(c.embed_text.startswith("Guide\nSection:") for c in chunks)
    assert "Topic: Cat > Folder" in chunks[0].embed_text


def test_long_sections_are_split_with_overlap() -> None:
    paragraphs = [f"Paragraph {i} " + "word " * 60 for i in range(12)]
    art = ArticleForChunking("9", "Long", None, None, "\n\n".join(paragraphs))
    chunks = chunk_article(art)
    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHARS + 400 for c in chunks)
    last_para_of_first = chunks[0].text.split("\n\n")[-1]
    assert chunks[1].text.startswith(last_para_of_first)  # overlap


def test_screenshot_descriptions_become_searchable_text() -> None:
    art = ArticleForChunking(
        "9", "Logo", None, None, "Click the button below.\n[IMAGE 1]\nDone. " * 20,
        image_descriptions={1: "Button labelled 'Upload Logo' in Design Settings"},
    )
    chunk = chunk_article(art)[0]
    assert "[Screenshot 1: Button labelled 'Upload Logo'" in chunk.text
    assert chunk.image_positions[0] == 1


def test_fts_query_is_safe_for_any_input() -> None:
    assert _to_fts_query('How do I "refund" a payment?) OR DROP') == '"refund" OR "payment" OR "drop"'
    assert _to_fts_query("?? !!") == ""


def test_rrf_rewards_chunks_found_by_both_methods() -> None:
    fused = _rrf([[("a", 9), ("b", 8)], [("b", 0.9), ("c", 0.8)]])
    assert fused[0][0] == "b"


@pytest.mark.parametrize("method", ["keyword", "vector", "hybrid"])
def test_each_search_method_finds_the_right_article(conn, method: str) -> None:  # type: ignore[no-untyped-def]
    hits = Searcher(conn).search("how do I refund a payment", method=method, k=3)
    assert hits[0].article_id == "1"


def test_removed_article_never_appears_and_index_cleans_up(conn) -> None:  # type: ignore[no-untyped-def]
    conn.execute("UPDATE articles SET active=0 WHERE article_id='1'")
    conn.commit()
    assert all(h.article_id != "1" for h in Searcher(conn).search("refund payment", k=5))
    report = index_mod.refresh_index(conn)
    assert report.removed == 1
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE article_id='1'").fetchone()[0] == 0


def test_unchanged_articles_are_not_reindexed(conn) -> None:  # type: ignore[no-untyped-def]
    report = index_mod.refresh_index(conn)
    assert (report.indexed, report.unchanged) == (0, 3)
