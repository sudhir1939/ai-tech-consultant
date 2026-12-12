"""SQLite storage. Approved versions are never changed again: they are the baseline."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .models import Scope

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, client TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meetings (
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
    title TEXT NOT NULL, transcript TEXT NOT NULL, created_at TEXT NOT NULL
);
-- One run of the agent team. Finished steps are kept, so a paused run continues where it stopped.
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
    meeting_ids TEXT NOT NULL, baseline_version INTEGER,
    status TEXT NOT NULL CHECK (status IN ('running','paused','failed','done')),
    error TEXT, version INTEGER, created_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    run_id INTEGER NOT NULL REFERENCES runs(id), name TEXT NOT NULL, output TEXT NOT NULL,
    model TEXT, calls INTEGER, input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER,
    created_at TEXT NOT NULL, PRIMARY KEY (run_id, name)
);
CREATE TABLE IF NOT EXISTS versions (
    project_id INTEGER NOT NULL REFERENCES projects(id), version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft','approved','rejected','replaced')),
    doc TEXT NOT NULL, created_at TEXT NOT NULL,
    decided_by TEXT, decided_at TEXT, reason TEXT, client_token TEXT UNIQUE,
    PRIMARY KEY (project_id, version)
);
CREATE TRIGGER IF NOT EXISTS approved_is_final BEFORE UPDATE ON versions WHEN OLD.status = 'approved'
BEGIN SELECT RAISE(ABORT, 'an approved version cannot be changed'); END;
-- Corrections people made to estimates. Active ones are shown to the Estimator next time.
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, version INTEGER NOT NULL,
    task_id TEXT NOT NULL, task TEXT NOT NULL, solution TEXT NOT NULL,
    ai_hours REAL NOT NULL, human_hours REAL NOT NULL, reason TEXT NOT NULL, author TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
    UNIQUE (project_id, version, task_id)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, project_id INTEGER,
    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
);
"""


class NotAllowed(ValueError):
    """The action is not possible in this state. The message is shown to the user."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def rows(self, sql: str, *args: object) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, *args: object) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute(sql, args).fetchone()
        return row

    def audit(self, project_id: int | None, actor: str, action: str, detail: str = "") -> None:
        self.db.execute(
            "INSERT INTO audit(at, project_id, actor, action, detail) VALUES (?,?,?,?,?)",
            (now(), project_id, actor, action, detail),
        )

    # ---------- projects and meetings ----------
    def add_project(self, name: str, client: str) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO projects(name, client, created_at) VALUES (?,?,?)", (name, client, now())
            )
            self.audit(cur.lastrowid, "user", "project_created", name)
        return int(cur.lastrowid or 0)

    def add_meeting(self, project_id: int, title: str, transcript: str) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO meetings(project_id, title, transcript, created_at) VALUES (?,?,?,?)",
                (project_id, title, transcript, now()),
            )
            self.audit(project_id, "user", "meeting_added", title)
        return int(cur.lastrowid or 0)

    # ---------- runs ----------
    def start_run(self, project_id: int) -> int:
        """A run reads every meeting that is not yet part of the approved scope."""
        if self.one("SELECT 1 FROM runs WHERE project_id=? AND status='running'", project_id):
            raise NotAllowed("The team is already working on this project.")
        baseline = self.baseline(project_id)
        done = set(baseline[1].meeting_ids) if baseline else set()
        meetings = self.rows("SELECT id FROM meetings WHERE project_id=? ORDER BY id", project_id)
        ids = [m["id"] for m in meetings if m["id"] not in done]
        if not ids:
            raise NotAllowed("There is no new meeting to work on. Add a transcript first.")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO runs(project_id, meeting_ids, baseline_version, status, created_at) "
                "VALUES (?,?,?,'running',?)",
                (project_id, json.dumps(ids), baseline[0] if baseline else None, now()),
            )
            self.audit(project_id, "user", "run_started", f"run {cur.lastrowid}, meetings {ids}")
        return int(cur.lastrowid or 0)

    def resume_run(self, run_id: int) -> None:
        with self.db:
            cur = self.db.execute(
                "UPDATE runs SET status='running', error=NULL WHERE id=? AND status IN ('paused','failed')", (run_id,)
            )
            if cur.rowcount != 1:
                raise NotAllowed("Only a paused run can be resumed.")

    def end_run(self, run_id: int, status: str, error: str | None = None, version: int | None = None) -> None:
        with self.db:
            self.db.execute(
                "UPDATE runs SET status=?, error=?, version=?, finished_at=? WHERE id=?",
                (status, error, version, now(), run_id),
            )

    def pause_interrupted(self) -> None:
        """At start-up: a run still marked 'running' belongs to a server that was stopped."""
        with self.db:
            self.db.execute(
                "UPDATE runs SET status='paused', error='The server was stopped during this run.' WHERE status='running'"
            )

    # ---------- versions ----------
    def baseline(self, project_id: int) -> tuple[int, Scope] | None:
        row = self.one(
            "SELECT version, doc FROM versions WHERE project_id=? AND status='approved' ORDER BY version DESC LIMIT 1",
            project_id,
        )
        return (row["version"], Scope.model_validate_json(row["doc"])) if row else None

    def version(self, project_id: int, version: int) -> tuple[sqlite3.Row, Scope]:
        row = self.one("SELECT * FROM versions WHERE project_id=? AND version=?", project_id, version)
        if row is None:
            raise KeyError(f"version {version} of project {project_id}")
        return row, Scope.model_validate_json(row["doc"])

    def add_draft(self, project_id: int, scope: Scope) -> int:
        with self.db:
            self.db.execute("UPDATE versions SET status='replaced' WHERE project_id=? AND status='draft'", (project_id,))
            row = self.one("SELECT COALESCE(MAX(version),0)+1 AS v FROM versions WHERE project_id=?", project_id)
            number = int(row["v"]) if row else 1
            self.db.execute(
                "INSERT INTO versions(project_id, version, status, doc, created_at) VALUES (?,?,'draft',?,?)",
                (project_id, number, scope.model_dump_json(), now()),
            )
            self.audit(project_id, "agents", "draft_created", f"version {number}")
        return number

    def save_draft(self, project_id: int, version: int, scope: Scope, actor: str, detail: str) -> None:
        with self.db:
            cur = self.db.execute(
                "UPDATE versions SET doc=? WHERE project_id=? AND version=? AND status='draft'",
                (scope.model_dump_json(), project_id, version),
            )
            if cur.rowcount != 1:
                raise NotAllowed("Only a draft can be edited.")
            self.audit(project_id, actor, "draft_edited", f"version {version}: {detail}")

    def decide(self, project_id: int, version: int, approve: bool, actor: str, reason: str = "") -> str | None:
        """Approve (returns the secret part of the client link) or reject a draft."""
        token = secrets.token_urlsafe(18) if approve else None
        status = "approved" if approve else "rejected"
        with self.db:
            cur = self.db.execute(
                "UPDATE versions SET status=?, decided_by=?, decided_at=?, reason=?, client_token=? "
                "WHERE project_id=? AND version=? AND status='draft'",
                (status, actor, now(), reason, token, project_id, version),
            )
            if cur.rowcount != 1:
                raise NotAllowed("This version is not a draft any more.")
            self.audit(project_id, actor, f"version_{status}", f"version {version}. {reason}".strip())
        return token

    # ---------- lessons ----------
    def set_lesson(
        self, project_id: int, version: int, task_id: str, task: str, solution: str,
        ai: float, human: float, reason: str, author: str,
    ) -> None:
        """Remember a correction. Setting the hours back to the AI's number removes it."""
        with self.db:
            self.db.execute(
                "DELETE FROM lessons WHERE project_id=? AND version=? AND task_id=?", (project_id, version, task_id)
            )
            if ai != human:
                self.db.execute(
                    "INSERT INTO lessons(project_id, version, task_id, task, solution, ai_hours, human_hours, "
                    "reason, author, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (project_id, version, task_id, task, solution, ai, human, reason, author, now()),
                )

    def switch_lesson(self, lesson_id: int, active: bool, actor: str = "user") -> None:
        with self.db:
            self.db.execute("UPDATE lessons SET active=? WHERE id=?", (int(active), lesson_id))
            self.audit(None, actor, "lesson_on" if active else "lesson_off", f"lesson {lesson_id}")

    def active_lessons(self, limit: int = 12) -> list[str]:
        """Only from approved versions: an edit somebody later threw away teaches nothing."""
        rows = self.rows(
            "SELECT l.* FROM lessons l JOIN versions v ON v.project_id=l.project_id AND v.version=l.version "
            "WHERE l.active=1 AND v.status='approved' ORDER BY l.id DESC LIMIT ?",
            limit,
        )
        return [
            f'"{r["task"]}" ({r["solution"]}): estimated {r["ai_hours"]:g} h, corrected to {r["human_hours"]:g} h'
            + (f" because: {r['reason']}" if r["reason"] else "")
            for r in rows
        ]
