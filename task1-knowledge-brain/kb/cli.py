"""Command line for the Knowledge Brain. Run from the task1-knowledge-brain folder:

    python -m kb.cli sync              # read sitemap, update page list
    python -m kb.cli crawl --limit 20  # download + parse 20 pending articles
    python -m kb.cli status            # what is done, pending, failed
    python -m kb.cli show 5000558373   # print one parsed article
    python -m kb.cli index             # chunk + embed new/changed articles
    python -m kb.cli search "how do I add a refund"   # try a search
    python -m kb.cli llm-test          # check your model API key works
"""

from __future__ import annotations

import argparse
import asyncio

from .config import settings
from .db import connect
from .ingestion.crawler import crawl
from .ingestion.sitemap import fetch_sitemap, parse_sitemap, sync_manifest


async def cmd_sync() -> None:
    xml_text = await fetch_sitemap(
        settings.sitemap_url, settings.user_agent, settings.crawl_timeout_seconds
    )
    entries = parse_sitemap(xml_text)
    conn = connect(settings.db_path)
    report = sync_manifest(conn, entries)
    print(f"Sitemap has {len(entries)} URLs. {report.summary()}")


async def cmd_crawl(limit: int | None) -> None:
    conn = connect(settings.db_path)
    report = await crawl(conn, settings, limit=limit)
    print(report.summary())


def cmd_status() -> None:
    conn = connect(settings.db_path)
    print("Pages by kind and status:")
    for row in conn.execute(
        "SELECT kind, status, COUNT(*) AS n FROM pages GROUP BY kind, status ORDER BY kind, status"
    ):
        print(f"  {row['kind']:<9} {row['status']:<8} {row['n']}")
    articles = conn.execute("SELECT COUNT(*) FROM articles WHERE active=1").fetchone()[0]
    images = conn.execute(
        "SELECT COUNT(*) FROM images i JOIN articles a USING(article_id) WHERE a.active=1"
    ).fetchone()[0]
    print(f"Active articles: {articles}, images in them: {images}")
    failed = list(conn.execute("SELECT url, last_error FROM pages WHERE status='failed' LIMIT 10"))
    for row in failed:
        print(f"  FAILED {row['url']} -> {row['last_error']}")


def cmd_show(article_id: str) -> None:
    conn = connect(settings.db_path)
    art = conn.execute("SELECT * FROM articles WHERE article_id=?", (article_id,)).fetchone()
    if not art:
        print("Not found. Run sync and crawl first.")
        return
    print(f"# {art['title']}\n{art['url']}\nCategory: {art['category']} / Folder: {art['folder']}\n")
    print(art["body_text"])
    for img in conn.execute("SELECT * FROM images WHERE article_id=? ORDER BY position", (article_id,)):
        print(f"\n[IMAGE {img['position']}] under '{img['section']}': {img['src']}")
        print(f"   before: ...{img['context_before'][-120:]}")


def cmd_index(strategy: str, force: bool) -> None:
    from .retrieval.index import refresh_index

    conn = connect(settings.db_path)
    print(refresh_index(conn, strategy=strategy, force=force).summary())


def cmd_search(query: str, method: str, k: int) -> None:
    from .retrieval.search import Searcher

    hits = Searcher(connect(settings.db_path)).search(query, method=method, k=k)
    if not hits:
        print("No results.")
    for i, hit in enumerate(hits, start=1):
        print(f"{i}. [{hit.score:.3f}] {hit.title} > {hit.section}\n   {hit.url}")
        print("   " + hit.text[:160].replace("\n", " ") + "...")


async def cmd_llm_test() -> None:
    from .llm import get_llm

    llm = get_llm()
    result = await llm.generate("You are concise.", "Say hello in five words.")
    print(f"{result.model}: {result.text.strip()}")
    print(f"tokens in/out: {result.input_tokens}/{result.output_tokens}, {result.latency_ms} ms")


def main() -> None:
    parser = argparse.ArgumentParser(prog="kb", description="Knowledge Brain tools")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sync", help="Read the sitemap and update the page list")
    crawl_p = sub.add_parser("crawl", help="Download and parse pending articles")
    crawl_p.add_argument("--limit", type=int, default=None, help="Max articles this run")
    sub.add_parser("status", help="Show ingestion progress")
    show_p = sub.add_parser("show", help="Print one parsed article")
    show_p.add_argument("article_id")
    sub.add_parser("llm-test", help="Check the model API key works")
    index_p = sub.add_parser("index", help="Chunk + embed new/changed articles")
    index_p.add_argument("--strategy", choices=["heading", "fixed"], default="heading")
    index_p.add_argument("--force", action="store_true", help="Re-index everything")
    search_p = sub.add_parser("search", help="Search the index")
    search_p.add_argument("query")
    search_p.add_argument("--method", choices=["vector", "hybrid", "keyword"], default="vector")
    search_p.add_argument("-k", type=int, default=5)

    args = parser.parse_args()
    if args.command == "index":
        cmd_index(args.strategy, args.force)
    elif args.command == "search":
        cmd_search(args.query, args.method, args.k)
    if args.command == "sync":
        asyncio.run(cmd_sync())
    elif args.command == "crawl":
        asyncio.run(cmd_crawl(args.limit))
    elif args.command == "status":
        cmd_status()
    elif args.command == "show":
        cmd_show(args.article_id)
    elif args.command == "llm-test":
        asyncio.run(cmd_llm_test())


if __name__ == "__main__":
    main()
