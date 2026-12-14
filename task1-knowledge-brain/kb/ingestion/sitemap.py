"""Step 1 of ingestion: read the sitemap and update the page list (manifest).

For every URL we decide:
  new       -> never seen before          -> status 'pending' (crawl it)
  changed   -> another lastmod moment      -> status 'pending' (crawl again)
  unchanged -> same lastmod as last time   -> leave it alone
  removed   -> was in the list, now gone   -> status 'removed', article hidden
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from xml.etree import ElementTree

import httpx

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
ARTICLE_RE = re.compile(r"/support/solutions/articles/(\d+)")


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: str | None
    kind: str
    article_id: str | None


@dataclass
class SyncReport:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: int = 0
    removed: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"new={len(self.new)} changed={len(self.changed)} "
            f"unchanged={self.unchanged} removed={len(self.removed)}"
        )


def classify_url(url: str) -> tuple[str, str | None]:
    """Return (kind, article_id) for a help-center URL."""
    if m := ARTICLE_RE.search(url):
        return "article", m.group(1)
    if "/support/solutions/folders/" in url:
        return "folder", None
    if re.search(r"/support/solutions/\d+$", url):
        return "category", None
    return "other", None


def parse_sitemap(xml_text: str) -> list[SitemapEntry]:
    """Turn sitemap XML into entries. Duplicates and non-http URLs are dropped."""
    root = ElementTree.fromstring(xml_text)
    seen: set[str] = set()
    entries: list[SitemapEntry] = []
    for node in root.findall("sm:url", SITEMAP_NS):
        loc = (node.findtext("sm:loc", default="", namespaces=SITEMAP_NS) or "").strip()
        if not loc.startswith(("http://", "https://")) or loc in seen:
            continue
        seen.add(loc)
        lastmod = node.findtext("sm:lastmod", default=None, namespaces=SITEMAP_NS)
        kind, article_id = classify_url(loc)
        entries.append(SitemapEntry(loc, lastmod.strip() if lastmod else None, kind, article_id))
    return entries


def same_moment(old: str | None, new: str | None) -> bool:
    """The help center writes the same moment in different time zones from one day to the next
    (17:38-07:00 is 06:08+05:30). Comparing the text would download everything again every day."""
    if old == new:
        return True
    if not old or not new:
        return False
    try:
        return datetime.fromisoformat(old) == datetime.fromisoformat(new)
    except (ValueError, TypeError):
        return False


async def fetch_sitemap(url: str, user_agent: str, timeout: float) -> str:
    async with httpx.AsyncClient(headers={"User-Agent": user_agent}, timeout=timeout) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.text


def sync_manifest(conn: sqlite3.Connection, entries: list[SitemapEntry]) -> SyncReport:
    """Compare the sitemap with the saved page list and update it in one transaction."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    report = SyncReport()
    existing = {
        row["url"]: row
        for row in conn.execute("SELECT url, lastmod, status FROM pages")
    }
    current_urls = {e.url for e in entries}

    with conn:  # one transaction: all of it is saved, or none of it
        for e in entries:
            old = existing.get(e.url)
            # Only articles hold answers. Category and folder pages are listed but
            # not crawled: each article's breadcrumb already names its category/folder.
            todo = "pending" if e.kind == "article" else "skipped"
            if old is None:
                conn.execute(
                    "INSERT INTO pages (url, kind, article_id, lastmod, status, first_seen, last_seen)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (e.url, e.kind, e.article_id, e.lastmod, todo, now, now),
                )
                report.new.append(e.url)
            elif not same_moment(old["lastmod"], e.lastmod) or old["status"] == "removed":
                # Changed, or came back after being removed: crawl again.
                conn.execute(
                    "UPDATE pages SET lastmod=?, status=?, attempts=0, last_error=NULL,"
                    " last_seen=? WHERE url=?",
                    (e.lastmod, todo, now, e.url),
                )
                report.changed.append(e.url)
            else:
                conn.execute("UPDATE pages SET last_seen=? WHERE url=?", (now, e.url))
                report.unchanged += 1

        for url, old in existing.items():
            if url not in current_urls and old["status"] != "removed":
                conn.execute("UPDATE pages SET status='removed' WHERE url=?", (url,))
                kind, article_id = classify_url(url)
                if kind == "article":
                    # Hide it so it can never appear in an answer again.
                    conn.execute(
                        "UPDATE articles SET active=0 WHERE article_id=?", (article_id,)
                    )
                report.removed.append(url)
    return report
