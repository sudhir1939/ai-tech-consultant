"""Step 2 of ingestion: download and parse every 'pending' article, politely.

Safeguards (each one is there for a reason):
  - Politeness: at most N requests at once, plus a pause after each request,
    so we never overload the help center.
  - robots.txt: pages the site asks bots not to visit are skipped.
  - Retries: timeouts, 429 and 5xx errors are retried with growing waits
    (1s, 2s, 4s ...). 404/410 means the page is gone; we do not retry it.
  - Checkpointing: each page's result is saved the moment it finishes.
    If the program stops, the next run continues with what is still pending.
  - Failure isolation: one broken page is recorded and skipped; the rest go on.
  - Idempotency: if an article's content hash has not changed, nothing is rewritten.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from .parser import ParseError, ParsedArticle, parse_article

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
GONE_STATUS = {404, 410}
MAX_BACKOFF_SECONDS = 60.0


@dataclass(frozen=True)
class FetchResult:
    outcome: str  # "ok" | "gone" | "failed"
    html: str = ""
    error: str = ""
    attempts: int = 1


@dataclass
class CrawlReport:
    attempted: int = 0
    updated: int = 0  # new or changed content saved
    unchanged: int = 0  # downloaded, but content hash was the same
    failed: int = 0
    gone: int = 0
    blocked: int = 0  # disallowed by robots.txt

    def summary(self) -> str:
        return (
            f"attempted={self.attempted} updated={self.updated} unchanged={self.unchanged} "
            f"failed={self.failed} gone={self.gone} blocked_by_robots={self.blocked}"
        )


async def fetch_with_retries(
    client: httpx.AsyncClient, url: str, max_attempts: int, backoff_base: float = 1.0
) -> FetchResult:
    error = ""
    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.get(url, follow_redirects=True)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            error = f"{type(exc).__name__}: {exc}"
            retry_after = None
        else:
            if resp.status_code == 200:
                return FetchResult("ok", html=resp.text, attempts=attempt)
            if resp.status_code in GONE_STATUS:
                return FetchResult("gone", error=f"HTTP {resp.status_code}", attempts=attempt)
            if resp.status_code not in RETRYABLE_STATUS:
                # e.g. 403: retrying will not help, so stop now.
                return FetchResult("failed", error=f"HTTP {resp.status_code}", attempts=attempt)
            error = f"HTTP {resp.status_code}"
            retry_after = _retry_after_seconds(resp)

        if attempt < max_attempts:
            wait = retry_after if retry_after is not None else backoff_base * 2 ** (attempt - 1)
            await asyncio.sleep(min(wait, MAX_BACKOFF_SECONDS))
    return FetchResult("failed", error=error, attempts=max_attempts)


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After", "")
    return float(value) if value.isdigit() else None


async def load_robots(client: httpx.AsyncClient, any_url: str) -> RobotFileParser:
    parts = urlsplit(any_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    parser = RobotFileParser(robots_url)
    try:
        resp = await client.get(robots_url)
        parser.parse(resp.text.splitlines() if resp.status_code == 200 else [])
    except httpx.HTTPError:
        parser.parse([])  # robots.txt unreachable: treat as no rules
    return parser


def pending_articles(conn: sqlite3.Connection, max_attempts: int, limit: int | None) -> list[sqlite3.Row]:
    sql = (
        "SELECT url, article_id, lastmod FROM pages"
        " WHERE kind='article' AND status IN ('pending', 'failed') AND attempts < ?"
        " ORDER BY url"
    )
    params: list[object] = [max_attempts]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return list(conn.execute(sql, params))


def store_article(conn: sqlite3.Connection, article: ParsedArticle, lastmod: str | None) -> bool:
    """Save a parsed article. Returns True if its content was new or changed."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    old = conn.execute(
        "SELECT content_hash, active FROM articles WHERE article_id=?", (article.article_id,)
    ).fetchone()
    if old and old["content_hash"] == article.content_hash and old["active"] == 1:
        return False

    # Keep image descriptions we already paid for, if the same image is still there.
    old_descriptions = {
        row["src"]: row["description"]
        for row in conn.execute(
            "SELECT src, description FROM images WHERE article_id=? AND description IS NOT NULL",
            (article.article_id,),
        )
    }
    with conn:
        conn.execute(
            "INSERT INTO articles (article_id, url, title, category, folder, body_text,"
            " content_hash, lastmod, ingested_at, active) VALUES (?,?,?,?,?,?,?,?,?,1)"
            " ON CONFLICT(article_id) DO UPDATE SET url=excluded.url, title=excluded.title,"
            " category=excluded.category, folder=excluded.folder, body_text=excluded.body_text,"
            " content_hash=excluded.content_hash, lastmod=excluded.lastmod,"
            " ingested_at=excluded.ingested_at, active=1",
            (
                article.article_id, article.url, article.title, article.category, article.folder,
                article.body_text, article.content_hash, lastmod, now,
            ),
        )
        conn.execute("DELETE FROM images WHERE article_id=?", (article.article_id,))
        conn.executemany(
            "INSERT INTO images (article_id, position, src, alt, section, context_before,"
            " context_after, description) VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    article.article_id, img.position, img.src, img.alt, img.section,
                    img.context_before, img.context_after, old_descriptions.get(img.src),
                )
                for img in article.images
            ],
        )
    return True


def _mark_page(
    conn: sqlite3.Connection, url: str, status: str, error: str | None, content_hash: str | None
) -> None:
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with conn:
        conn.execute(
            "UPDATE pages SET status=?, attempts=attempts+1, last_error=?,"
            " content_hash=COALESCE(?, content_hash), fetched_at=? WHERE url=?",
            (status, error, content_hash, now, url),
        )


async def crawl(
    conn: sqlite3.Connection,
    settings: Settings,
    limit: int | None = None,
    client: httpx.AsyncClient | None = None,
    backoff_base: float = 1.0,
) -> CrawlReport:
    rows = pending_articles(conn, settings.crawl_max_attempts, limit)
    report = CrawlReport()
    if not rows:
        return report

    raw_dir: Path = settings.raw_html_dir
    raw_dir.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    client = client or httpx.AsyncClient(
        headers={"User-Agent": settings.user_agent}, timeout=settings.crawl_timeout_seconds
    )
    robots = await load_robots(client, rows[0]["url"])
    slots = asyncio.Semaphore(settings.crawl_concurrency)

    async def process(row: sqlite3.Row) -> None:
        url, article_id = row["url"], row["article_id"]
        report.attempted += 1
        if not robots.can_fetch(settings.user_agent, url):
            _mark_page(conn, url, "failed", "disallowed by robots.txt", None)
            report.blocked += 1
            return
        async with slots:
            result = await fetch_with_retries(
                client, url, settings.crawl_max_attempts, backoff_base
            )
            await asyncio.sleep(settings.crawl_delay_seconds)  # be polite

        if result.outcome == "gone":
            _mark_page(conn, url, "gone", result.error, None)
            with conn:
                conn.execute("UPDATE articles SET active=0 WHERE article_id=?", (article_id,))
            report.gone += 1
            return
        if result.outcome == "failed":
            _mark_page(conn, url, "failed", result.error, None)
            report.failed += 1
            return

        # Keep the raw page so we can re-parse later without downloading again.
        (raw_dir / f"{article_id}.html").write_text(result.html, encoding="utf-8")
        try:
            article = parse_article(result.html, url, article_id)
        except ParseError as exc:
            _mark_page(conn, url, "failed", str(exc), None)
            report.failed += 1
            return

        changed = store_article(conn, article, row["lastmod"])
        _mark_page(conn, url, "done", None, article.content_hash)
        if changed:
            report.updated += 1
        else:
            report.unchanged += 1

    try:
        await asyncio.gather(*(process(r) for r in rows))
    finally:
        if own_client:
            await client.aclose()
    return report
