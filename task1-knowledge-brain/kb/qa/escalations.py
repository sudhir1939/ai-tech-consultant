"""Human-expert loop.

1. When the Knowledge Brain cannot answer, it opens an escalation (question, reason, evidence seen).
2. An expert resolves it with an answer and a scope:
     general           - true for every customer -> published into search, cited as "Expert answer"
     customer_specific - only true for that one case -> stored, but never shown to other customers
   General answers can have an expiry date, after which they stop being used.
3. Resolving the same escalation again creates a new version; the old one is switched off.
4. Every escalated question is appended to evaluation/escalated_questions.jsonl so it becomes a
   test case for the next eval run.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, date, datetime
from typing import Literal

from ..config import TASK_DIR

Scope = Literal["general", "customer_specific"]
EVAL_FILE = TASK_DIR / "evaluation" / "escalated_questions.jsonl"

SCHEMA = """
CREATE TABLE IF NOT EXISTS escalations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    question      TEXT NOT NULL,
    question_key  TEXT NOT NULL,            -- normalised question, to avoid duplicates
    reason        TEXT NOT NULL,
    evidence      TEXT NOT NULL,            -- JSON list of chunk ids the system looked at
    status        TEXT NOT NULL DEFAULT 'open',   -- open | resolved | dismissed
    created_at    TEXT NOT NULL,
    resolved_at   TEXT
);
CREATE TABLE IF NOT EXISTS expert_answers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    escalation_id INTEGER NOT NULL REFERENCES escalations(id),
    version       INTEGER NOT NULL,
    answer        TEXT NOT NULL,
    scope         TEXT NOT NULL,            -- general | customer_specific
    author        TEXT NOT NULL,
    source_urls   TEXT NOT NULL,            -- JSON list, optional supporting links
    expires_on    TEXT,                     -- YYYY-MM-DD or NULL
    created_at    TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _key(question: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", question.lower()).strip()


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def create_escalation(
    conn: sqlite3.Connection, question: str, reason: str, evidence: list[str]
) -> int:
    """Open an escalation, or return the open one for the same question."""
    ensure_schema(conn)
    key = _key(question)
    existing = conn.execute(
        "SELECT id FROM escalations WHERE question_key=? AND status='open'", (key,)
    ).fetchone()
    if existing:
        return int(existing["id"])
    with conn:
        cur = conn.execute(
            "INSERT INTO escalations (question, question_key, reason, evidence, created_at)"
            " VALUES (?,?,?,?,?)",
            (question, key, reason, json.dumps(evidence), _now()),
        )
    _record_for_evals(question, reason)
    return int(cur.lastrowid or 0)


def list_escalations(conn: sqlite3.Connection, status: str | None = "open") -> list[dict[str, object]]:
    ensure_schema(conn)
    sql = "SELECT * FROM escalations" + (" WHERE status=?" if status else "") + " ORDER BY id DESC"
    return [dict(r) for r in conn.execute(sql, (status,) if status else ())]


def resolve_escalation(
    conn: sqlite3.Connection,
    escalation_id: int,
    answer: str,
    scope: Scope,
    author: str,
    source_urls: list[str] | None = None,
    expires_on: date | None = None,
) -> int:
    """Store an expert answer as a new version. Returns the expert answer id."""
    ensure_schema(conn)
    esc = conn.execute("SELECT * FROM escalations WHERE id=?", (escalation_id,)).fetchone()
    if esc is None:
        raise KeyError(f"Escalation {escalation_id} not found")
    if not answer.strip():
        raise ValueError("Expert answer is empty")

    prev = conn.execute(
        "SELECT MAX(version) FROM expert_answers WHERE escalation_id=?", (escalation_id,)
    ).fetchone()[0]
    with conn:
        conn.execute("UPDATE expert_answers SET active=0 WHERE escalation_id=?", (escalation_id,))
        cur = conn.execute(
            "INSERT INTO expert_answers (escalation_id, version, answer, scope, author, source_urls,"
            " expires_on, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                escalation_id, (prev or 0) + 1, answer.strip(), scope, author,
                json.dumps(source_urls or []), expires_on.isoformat() if expires_on else None, _now(),
            ),
        )
        conn.execute(
            "UPDATE escalations SET status='resolved', resolved_at=? WHERE id=?", (_now(), escalation_id)
        )
        _publish(conn, escalation_id, esc["question"], answer.strip(), scope, author)
    return int(cur.lastrowid or 0)


def _publish(
    conn: sqlite3.Connection, escalation_id: int, question: str, answer: str, scope: str, author: str
) -> None:
    """General answers become a searchable 'article'; customer-specific ones are hidden."""
    article_id = f"expert-{escalation_id}"
    body = f"Question: {question}\n\nAnswer from the support team: {answer}"
    content_hash = hashlib.sha256(body.encode()).hexdigest()
    conn.execute(
        "INSERT INTO articles (article_id, url, title, category, folder, body_text, content_hash,"
        " lastmod, ingested_at, active) VALUES (?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(article_id) DO UPDATE SET title=excluded.title, body_text=excluded.body_text,"
        " content_hash=excluded.content_hash, ingested_at=excluded.ingested_at, active=excluded.active",
        (
            article_id, f"expert://escalations/{escalation_id}", f"Expert answer: {question[:120]}",
            "Expert answers", author, body, content_hash, None, _now(), 1 if scope == "general" else 0,
        ),
    )


def expire_expert_answers(conn: sqlite3.Connection, today: date | None = None) -> int:
    """Switch off general expert answers past their expiry date. Returns how many."""
    ensure_schema(conn)
    today_s = (today or date.today()).isoformat()
    expired = [
        r["escalation_id"]
        for r in conn.execute(
            "SELECT escalation_id FROM expert_answers WHERE active=1 AND expires_on IS NOT NULL"
            " AND expires_on < ?",
            (today_s,),
        )
    ]
    with conn:
        for esc_id in expired:
            conn.execute("UPDATE expert_answers SET active=0 WHERE escalation_id=?", (esc_id,))
            conn.execute("UPDATE articles SET active=0 WHERE article_id=?", (f"expert-{esc_id}",))
    return len(expired)


def _record_for_evals(question: str, reason: str) -> None:
    EVAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with EVAL_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"question": question, "reason": reason, "at": _now()}) + "\n")
