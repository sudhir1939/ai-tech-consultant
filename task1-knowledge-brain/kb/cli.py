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


async def cmd_ask(question: str) -> None:
    from .llm import get_llm
    from .qa.answer import AnswerService
    from .qa.models import QueryRequest
    from .retrieval.search import Searcher

    conn = connect(settings.db_path)
    service = AnswerService(conn, Searcher(conn), get_llm())
    r = await service.answer(QueryRequest(question=question))
    print(f"[{r.status}] (top relevance {r.top_relevance}, {r.latency_ms} ms, model {r.model})\n")
    print(r.answer)
    if r.missing:
        print(f"\nMissing: {r.missing}")
    for s in r.sources:
        print(f"  {s.label}: {s.title} > {s.section}\n      {s.url}")
    if r.images:
        print(f"  Screenshots: {len(r.images)} (first: {r.images[0].src})")
    if r.escalation_id:
        print(f"\nEscalated to a human expert: escalation #{r.escalation_id}")


def cmd_escalations() -> None:
    from .qa.escalations import list_escalations

    rows = list_escalations(connect(settings.db_path), status="open")
    if not rows:
        print("No open escalations.")
    for row in rows:
        print(f"#{row['id']}  {row['question']}\n      reason: {row['reason']}")


def cmd_resolve(escalation_id: int, answer: str, scope: str, author: str, expires: str | None) -> None:
    from datetime import date

    from .qa.escalations import resolve_escalation
    from .retrieval.index import refresh_index

    conn = connect(settings.db_path)
    expires_on = date.fromisoformat(expires) if expires else None
    answer_id = resolve_escalation(conn, escalation_id, answer, scope, author, expires_on=expires_on)  # type: ignore[arg-type]
    report = refresh_index(conn)
    print(f"Saved expert answer #{answer_id} ({scope}). Index: {report.summary()}")


async def cmd_describe(limit: int | None) -> None:
    from .llm import get_llm
    from .multimodal.describe import describe_images

    conn = connect(settings.db_path)
    report = await describe_images(conn, settings, get_llm(), limit=limit)
    print(report.summary())
    print("Run `index` next so the new descriptions become searchable.")


async def cmd_update(describe_limit: int) -> None:
    from dataclasses import asdict

    from .ingestion.pipeline import run_update
    from .llm import get_llm

    try:
        llm = get_llm()
    except Exception as exc:
        print(f"No model available ({exc}); screenshots will not be described this run.")
        llm = None
    report = await run_update(settings, llm, describe_limit=describe_limit)
    for key, value in asdict(report).items():
        print(f"{key:>24}: {value}")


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

    ask_p = sub.add_parser("ask", help="Answer a question with citations")
    ask_p.add_argument("question")
    sub.add_parser("escalations", help="List questions waiting for a human expert")
    res_p = sub.add_parser("resolve", help="Answer an escalation as the human expert")
    res_p.add_argument("escalation_id", type=int)
    res_p.add_argument("answer")
    res_p.add_argument("--scope", choices=["general", "customer_specific"], default="general")
    res_p.add_argument("--author", default="support-expert")
    res_p.add_argument("--expires", default=None, help="YYYY-MM-DD after which the answer is not used")

    desc_p = sub.add_parser("describe", help="Describe screenshots with the vision model")
    desc_p.add_argument("--limit", type=int, default=50)

    upd_p = sub.add_parser("update", help="One full update: sync, crawl, describe, index")
    upd_p.add_argument("--describe-limit", type=int, default=settings.describe_per_update)

    args = parser.parse_args()
    if args.command == "update":
        asyncio.run(cmd_update(args.describe_limit))
    elif args.command == "describe":
        asyncio.run(cmd_describe(args.limit))
    elif args.command == "ask":
        asyncio.run(cmd_ask(args.question))
    elif args.command == "escalations":
        cmd_escalations()
    elif args.command == "resolve":
        cmd_resolve(args.escalation_id, args.answer, args.scope, args.author, args.expires)
    elif args.command == "index":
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
