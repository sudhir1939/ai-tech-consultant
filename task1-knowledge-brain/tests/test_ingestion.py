"""Tests for ingestion. No internet needed: web responses are faked."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from kb.config import Settings
from kb.db import connect
from kb.ingestion.crawler import crawl, fetch_with_retries
from kb.ingestion.parser import parse_article
from kb.ingestion.pipeline import RUNS_SCHEMA, close_interrupted_runs, last_runs
from kb.ingestion.sitemap import same_moment, parse_sitemap, sync_manifest

BASE = "https://help.example.com/support/solutions/articles"

ARTICLE_HTML = """
<html><body>
<nav>Menu Pricing Login</nav>
<img src="https://cdn.example.com/holiday-banner.jpg">
<div class="breadcrumb">
  <a href="/support/solutions">Solution home</a>
  <a href="/support/solutions/1">Section: Emails</a>
  <a href="/support/solutions/folders/2">Email Accounts</a>
</div>
<article class="article-body" id="article-body">
  <h1 class="post-title heading"> Email Forwarders </h1>
  <p class="the-article-link"><a href="#">link</a></p>
  <h2>Setting it up</h2>
  <p>Open <strong>Settings</strong> &gt; Email.</p>
  <p><img src="/helpdesk/attachments/123" alt="email settings screen"></p>
  <ul><li>Click Save</li><li>Wait 5 minutes</li></ul>
  <table><tr><th>Plan</th><th>Limit</th></tr><tr><td>Pro</td><td>10</td></tr></table>
</article>
<footer>Copyright</footer>
</body></html>
"""


def sitemap_xml(urls: dict[str, str]) -> str:
    items = "".join(f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" for u, m in urls.items())
    return (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{items}</urlset>"
    )


def test_parser_keeps_content_and_drops_page_noise() -> None:
    art = parse_article(ARTICLE_HTML, f"{BASE}/100-email", "100")
    assert art.title == "Email Forwarders"
    assert (art.category, art.folder) == ("Emails", "Email Accounts")
    assert "## Setting it up" in art.body_text
    assert "- Click Save" in art.body_text
    assert "Plan | Limit" in art.body_text
    assert "Menu Pricing" not in art.body_text and "Copyright" not in art.body_text


def test_parser_links_image_to_its_section_and_context() -> None:
    art = parse_article(ARTICLE_HTML, f"{BASE}/100-email", "100")
    assert len(art.images) == 1  # the holiday banner outside the article is ignored
    img = art.images[0]
    assert img.src == "https://help.example.com/helpdesk/attachments/123"
    assert img.section == "Setting it up"
    assert "Settings > Email" in img.context_before
    assert "Click Save" in img.context_after
    assert "[IMAGE 1]" in art.body_text


def test_sitemap_sync_detects_new_changed_unchanged_removed(tmp_path: Path) -> None:
    conn = connect(tmp_path / "kb.db")
    a, b, c = f"{BASE}/1-a", f"{BASE}/2-b", f"{BASE}/3-c"

    first = sync_manifest(conn, parse_sitemap(sitemap_xml({a: "2026-01-01", b: "2026-01-01"})))
    assert len(first.new) == 2

    # Next day: a unchanged, b updated, c added. Then b disappears.
    second = sync_manifest(
        conn, parse_sitemap(sitemap_xml({a: "2026-01-01", b: "2026-02-01", c: "2026-02-01"}))
    )
    assert (second.unchanged, second.changed, second.new) == (1, [b], [c])

    third = sync_manifest(conn, parse_sitemap(sitemap_xml({a: "2026-01-01", c: "2026-02-01"})))
    assert third.removed == [b]
    status = conn.execute("SELECT status FROM pages WHERE url=?", (b,)).fetchone()[0]
    assert status == "removed"


def test_sitemap_drops_duplicates() -> None:
    xml = sitemap_xml({f"{BASE}/1-a": "x"}).replace("</urlset>", f"<url><loc>{BASE}/1-a</loc></url></urlset>")
    assert len(parse_sitemap(xml)) == 1


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler)


def test_fetch_retries_server_errors_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, text="ok")

    async def run() -> None:
        async with _client(httpx.MockTransport(handler)) as client:
            result = await fetch_with_retries(client, f"{BASE}/1", max_attempts=4, backoff_base=0)
        assert (result.outcome, result.attempts) == ("ok", 3)

    asyncio.run(run())


def test_fetch_does_not_retry_missing_pages() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404)

    async def run() -> None:
        async with _client(httpx.MockTransport(handler)) as client:
            result = await fetch_with_retries(client, f"{BASE}/1", max_attempts=4, backoff_base=0)
        assert result.outcome == "gone" and calls["n"] == 1

    asyncio.run(run())


def test_crawl_is_resumable_isolates_failures_and_skips_unchanged(tmp_path: Path) -> None:
    settings = replace(Settings(), data_dir=tmp_path, crawl_delay_seconds=0, crawl_max_attempts=2)
    conn = connect(settings.db_path)
    good, bad = f"{BASE}/100-good", f"{BASE}/200-bad"
    sync_manifest(conn, parse_sitemap(sitemap_xml({good: "d1", bad: "d1"})))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if "200-bad" in str(request.url):
            return httpx.Response(500)
        return httpx.Response(200, text=ARTICLE_HTML)

    async def run(limit: int | None = None):  # type: ignore[no-untyped-def]
        async with _client(httpx.MockTransport(handler)) as client:
            return await crawl(conn, settings, limit=limit, client=client, backoff_base=0)

    # Run 1 stops after one page (like a crash). Run 2 continues with the rest.
    first = asyncio.run(run(limit=1))
    assert first.attempted == 1
    second = asyncio.run(run())
    assert second.attempted == 1 and second.failed == 1  # the bad page did not stop the job
    assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1

    # Same content downloaded again must not be rewritten (no duplicates).
    conn.execute("UPDATE pages SET status='pending' WHERE url=?", (good,))
    third = asyncio.run(run())
    assert third.unchanged == 1 and third.updated == 0
    assert conn.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 1


@pytest.mark.parametrize(("old", "new", "same"), [
    ("2026-06-17T17:38:26-07:00", "2026-06-18T06:08:26+05:30", True),  # real pair from the live sitemap
    ("2026-12-03T10:19:35-07:00", "2026-12-08T00:00:17+05:30", False),
    ("2026-06-17", "2026-06-17T00:00:00+00:00", False),  # cannot be compared: read the page again
    (None, "2026-06-17", False),
])
def test_time_zone_is_not_a_change(old: str | None, new: str, same: bool) -> None:
    assert same_moment(old, new) is same


def test_update_cut_off_by_a_stop_is_not_shown_as_running(tmp_path: Path) -> None:
    conn = connect(tmp_path / "kb.db")
    conn.executescript(RUNS_SCHEMA)
    conn.execute("INSERT INTO update_runs (started_at, status) VALUES ('2026-12-14', 'running')")
    assert close_interrupted_runs(conn) == 1
    assert last_runs(conn)[0]["status"] == "interrupted"
