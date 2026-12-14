"""One full update, in order. Used by the daily schedule, the API and the command line.

  1. sync      - read the sitemap; mark new/changed pages pending, removed pages hidden
  2. crawl     - download + parse pending articles (only what changed)
  3. expire    - switch off expert answers past their expiry date
  4. describe  - describe new screenshots (limited per run; continues next run)
  5. index     - re-chunk and re-embed only articles whose text or screenshots changed

Each step's result is kept in the report, and the report is saved to the `update_runs` table so
the status page can show what the last update did.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from ..config import Settings
from ..db import connect
from ..llm import LLM
from ..multimodal.describe import describe_images
from ..qa.escalations import expire_expert_answers
from ..retrieval.index import refresh_index
from .crawler import crawl
from .sitemap import fetch_sitemap, parse_sitemap, sync_manifest

RUNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS update_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,      -- running | ok | failed | interrupted
    report      TEXT                -- JSON
);
"""


@dataclass
class UpdateReport:
    added: int = 0
    changed: int = 0
    removed: int = 0
    crawl: str = ""
    expired_expert_answers: int = 0
    describe: str = ""
    index: str = ""
    errors: list[str] = field(default_factory=list)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def run_update(
    settings: Settings, llm: LLM | None, describe_limit: int = 200, crawl_limit: int | None = None
) -> UpdateReport:
    conn = connect(settings.db_path)
    conn.executescript(RUNS_SCHEMA)
    with conn:
        run_id = conn.execute(
            "INSERT INTO update_runs (started_at, status) VALUES (?, 'running')", (_now(),)
        ).lastrowid
    report = UpdateReport()
    try:
        xml_text = await fetch_sitemap(settings.sitemap_url, settings.user_agent, settings.crawl_timeout_seconds)
        sync = sync_manifest(conn, parse_sitemap(xml_text))
        report.added, report.changed, report.removed = len(sync.new), len(sync.changed), len(sync.removed)

        report.crawl = (await crawl(conn, settings, limit=crawl_limit)).summary()
        report.expired_expert_answers = expire_expert_answers(conn)

        if llm is not None and describe_limit > 0:
            try:
                report.describe = (await describe_images(conn, settings, llm, limit=describe_limit)).summary()
            except Exception as exc:  # a model outage must not block the text update
                report.errors.append(f"describe: {type(exc).__name__}: {exc}")

        # Embedding is slow CPU work: run it in a thread with its own connection,
        # so the API keeps answering while the index updates.
        report.index = await asyncio.to_thread(_index_in_thread, settings)
        status = "ok" if not report.errors else "failed"
    except Exception as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
        status = "failed"
    _finish(conn, run_id, status, report)
    return report


def _index_in_thread(settings: Settings) -> str:
    return refresh_index(connect(settings.db_path)).summary()


def _finish(conn: sqlite3.Connection, run_id: int | None, status: str, report: UpdateReport) -> None:
    with conn:
        conn.execute(
            "UPDATE update_runs SET finished_at=?, status=?, report=? WHERE id=?",
            (_now(), status, json.dumps(asdict(report)), run_id),
        )


def close_interrupted_runs(conn: sqlite3.Connection) -> int:
    """Called when the server starts: an update still marked 'running' was cut off by a stop."""
    conn.executescript(RUNS_SCHEMA)
    with conn:
        return conn.execute(
            "UPDATE update_runs SET status='interrupted', finished_at=? WHERE status='running'", (_now(),)
        ).rowcount


def last_runs(conn: sqlite3.Connection, n: int = 5) -> list[dict[str, object]]:
    conn.executescript(RUNS_SCHEMA)
    rows = conn.execute("SELECT * FROM update_runs ORDER BY id DESC LIMIT ?", (n,))
    return [
        {**dict(r), "report": json.loads(r["report"]) if r["report"] else None} for r in rows
    ]
