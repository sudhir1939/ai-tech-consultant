"""Everything the API and the web pages share: one database connection, the searcher, the
answer service, and the background update job. Created once when the server starts."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from ..config import Settings
from ..db import connect
from ..ingestion.pipeline import UpdateReport, close_interrupted_runs, run_update
from ..llm import LLM, get_llm
from ..qa.answer import AnswerService
from ..qa.escalations import ensure_schema as ensure_escalation_schema
from ..retrieval.index import refresh_index
from ..retrieval.search import Searcher


@dataclass
class UpdateJob:
    running: bool = False
    started_at: str | None = None
    last_report: dict[str, object] | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)


class Services:
    def __init__(self, settings: Settings, llm_factory: Callable[[], LLM] = get_llm) -> None:
        self.settings = settings
        self.conn: sqlite3.Connection = connect(settings.db_path)
        ensure_escalation_schema(self.conn)
        close_interrupted_runs(self.conn)
        self.searcher = Searcher(self.conn)
        self.llm: LLM | None
        self.llm_error: str | None = None
        try:
            self.llm = llm_factory()
        except Exception as exc:  # e.g. missing API key: search still works, answering does not
            self.llm, self.llm_error = None, str(exc)
        self.answers = AnswerService(self.conn, self.searcher, self.llm) if self.llm else None
        self.job = UpdateJob()
        self.scheduler: asyncio.Task[None] | None = None

    # ---- index -------------------------------------------------------------------------
    async def refresh_index(self) -> str:
        """Re-index in a worker thread (embedding is slow), then reload search vectors."""
        summary = await asyncio.to_thread(lambda: refresh_index(connect(self.settings.db_path)).summary())
        self.searcher.reload()
        return summary

    # ---- update job --------------------------------------------------------------------
    def start_update(self, describe_limit: int | None = None) -> bool:
        """Start an update in the background. Returns False if one is already running."""
        if self.job.running:
            return False
        limit = self.settings.describe_per_update if describe_limit is None else describe_limit
        self.job = UpdateJob(running=True, started_at=datetime.now().isoformat(timespec="seconds"))
        self.job.task = asyncio.create_task(self._run_update(limit))
        return True

    async def _run_update(self, describe_limit: int) -> None:
        try:
            report: UpdateReport = await run_update(self.settings, self.llm, describe_limit=describe_limit)
            self.job.last_report = asdict(report)
        except Exception as exc:
            self.job.last_report = {"errors": [f"{type(exc).__name__}: {exc}"]}
        finally:
            self.searcher.reload()
            self.job.running = False

    # ---- daily schedule ----------------------------------------------------------------
    def start_scheduler(self) -> None:
        hour = self.settings.daily_update_hour
        if hour.strip() == "":
            return
        self.scheduler = asyncio.create_task(self._daily_loop(int(hour)))

    async def _daily_loop(self, hour: int) -> None:
        while True:
            now = datetime.now()
            next_run = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if next_run <= now:
                next_run += timedelta(days=1)
            await asyncio.sleep((next_run - now).total_seconds())
            self.start_update()

    async def close(self) -> None:
        for task in (self.scheduler, self.job.task):
            if task and not task.done():
                task.cancel()
        self.conn.close()
