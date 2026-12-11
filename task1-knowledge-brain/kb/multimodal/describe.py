"""Describe screenshots with a vision model so their content becomes searchable.

For each image without a description:
  1. Download it politely (same delay as the crawler), skip non-images and huge files.
  2. Send it with the article title, section and nearby text to the model (prompt image_v1).
  3. Check the reply is JSON in the ImageDescription shape (one retry if not).
  4. Save a compact text version into images.description, plus model, prompt version, tokens.

Progress is saved after every image, so the job can stop (e.g. free-tier daily limit) and
continue next time. Descriptions are kept when an article is re-crawled and the image is unchanged,
so each image is paid for once. After describing, run `index` so the new text is searchable.

Order: images from articles in our eval questions first (to measure the effect), then the rest,
skipping "Software Updates"/"Changelog" release notes, which are rarely what customers ask about.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..config import TASK_DIR, Settings
from ..llm import LLM, ImageInput

PROMPT_VERSION = "image_v1"
PROMPT_FILE = Path(__file__).resolve().parent.parent / "prompts" / f"{PROMPT_VERSION}.md"
EVAL_QUESTIONS = TASK_DIR / "evaluation" / "retrieval_questions.jsonl"
MAX_IMAGE_BYTES = 5_000_000
MIN_IMAGE_BYTES = 1_500  # smaller files are icons/spacers
ALLOWED_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

NEW_COLUMNS = {
    "description_json": "TEXT",
    "description_model": "TEXT",
    "description_prompt": "TEXT",
    "description_status": "TEXT",  # done | skipped | failed
    "description_error": "TEXT",
    "input_tokens": "INTEGER",
    "output_tokens": "INTEGER",
    "described_at": "TEXT",
}


class ImageDescription(BaseModel):
    useful: bool
    description: str = Field(min_length=1)
    visible_text: list[str] = Field(default_factory=list)
    uncertain: str | None = None

    def as_search_text(self) -> str:
        """Compact text that is placed into the article chunk where the image sits."""
        text = self.description.strip()
        if self.visible_text:
            text += " Visible labels: " + "; ".join(t.strip() for t in self.visible_text[:25] if t.strip()) + "."
        if self.uncertain:
            text += f" (Unclear: {self.uncertain.strip()})"
        return text


@dataclass
class DescribeReport:
    described: int = 0
    not_useful: int = 0
    skipped: int = 0
    failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    stopped_reason: str = ""

    def summary(self) -> str:
        s = (
            f"described={self.described} (not useful={self.not_useful}) skipped={self.skipped} "
            f"failed={self.failed} tokens in/out={self.input_tokens}/{self.output_tokens}"
        )
        return s + (f" STOPPED: {self.stopped_reason}" if self.stopped_reason else "")


class RateLimited(Exception):
    """The model provider says we have used up our quota."""


def ensure_columns(conn: sqlite3.Connection) -> None:
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(images)")}
    with conn:
        for name, kind in NEW_COLUMNS.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE images ADD COLUMN {name} {kind}")


def priority_article_ids() -> list[str]:
    if not EVAL_QUESTIONS.exists():
        return []
    ids: list[str] = []
    for line in EVAL_QUESTIONS.read_text(encoding="utf-8").splitlines():
        if line.strip():
            ids.extend(json.loads(line)["expected"])
    return ids


def images_to_describe(conn: sqlite3.Connection, limit: int | None) -> list[sqlite3.Row]:
    priority = priority_article_ids()
    placeholders = ",".join("?" * len(priority)) or "''"
    sql = (
        "SELECT i.article_id, i.position, i.src, i.section, i.context_before, i.context_after, a.title"
        " FROM images i JOIN articles a USING(article_id)"
        " WHERE a.active=1 AND i.description IS NULL AND COALESCE(i.description_status,'') IN ('', 'failed')"
        " AND a.title NOT LIKE '%Software Updates%' AND a.title NOT LIKE 'Changelog%'"
        f" ORDER BY (i.article_id IN ({placeholders})) DESC, i.article_id, i.position"
    )
    params: list[object] = list(priority)
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return list(conn.execute(sql, params))


def parse_reply(text: str) -> ImageDescription:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in reply")
    try:
        return ImageDescription.model_validate(json.loads(cleaned[start : end + 1]))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(str(exc)) from exc


def build_prompt(row: sqlite3.Row) -> str:
    return (
        f"Article: {row['title']}\nSection: {row['section']}\n"
        f"Text before the screenshot: ...{(row['context_before'] or '')[-300:]}\n"
        f"Text after the screenshot: {(row['context_after'] or '')[:300]}...\n\n"
        "Describe the screenshot."
    )


async def download_image(client: httpx.AsyncClient, url: str) -> tuple[bytes, str] | str:
    """Returns (bytes, mime type) or a reason string why the image was skipped."""
    try:
        resp = await client.get(url, follow_redirects=True)
    except httpx.HTTPError as exc:
        return f"download error: {type(exc).__name__}"
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    mime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime not in ALLOWED_TYPES:
        return f"not a supported image ({mime or 'unknown type'})"
    if not MIN_IMAGE_BYTES <= len(resp.content) <= MAX_IMAGE_BYTES:
        return f"size {len(resp.content)} bytes outside limits"
    return resp.content, mime


def _status_code(exc: Exception) -> int | None:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _is_rate_limit(exc: Exception) -> bool:
    return _status_code(exc) == 429 or "RESOURCE_EXHAUSTED" in str(exc) or "rate limit" in str(exc).lower()


def _is_temporary(exc: Exception) -> bool:
    """Provider overloaded ("high demand") or a server hiccup: worth retrying after a pause."""
    return _status_code(exc) in {500, 502, 503, 504, 529} or "UNAVAILABLE" in str(exc)


async def describe_one(llm: LLM, system: str, prompt: str, image: ImageInput) -> tuple[ImageDescription, int, int, str]:
    """Call the model with retries. Raises RateLimited if the quota keeps refusing us."""
    tokens_in = tokens_out = 0
    for attempt in range(1, 4):
        try:
            result = await llm.generate(system, prompt, images=[image])
        except Exception as exc:  # provider SDKs raise their own error types
            if _is_rate_limit(exc):
                if attempt == 3:
                    raise RateLimited(str(exc)[:200]) from exc
                await asyncio.sleep(20 * attempt)  # wait for the per-minute window to reset
                continue
            if _is_temporary(exc) and attempt < 3:
                await asyncio.sleep(5 * 2 ** (attempt - 1))  # 5 s, then 10 s
                continue
            raise
        tokens_in += result.input_tokens
        tokens_out += result.output_tokens
        try:
            return parse_reply(result.text), tokens_in, tokens_out, result.model
        except ValueError:
            prompt += "\n\nYour previous reply was not valid JSON. Reply with ONLY the JSON object."
    raise ValueError("no valid JSON after retries")


async def describe_images(
    conn: sqlite3.Connection,
    settings: Settings,
    llm: LLM,
    limit: int | None = 50,
    client: httpx.AsyncClient | None = None,
    delay_seconds: float | None = None,
) -> DescribeReport:
    ensure_columns(conn)
    system = PROMPT_FILE.read_text(encoding="utf-8")
    delay = settings.crawl_delay_seconds if delay_seconds is None else delay_seconds
    report = DescribeReport()
    own_client = client is None
    client = client or httpx.AsyncClient(
        headers={"User-Agent": settings.user_agent}, timeout=settings.crawl_timeout_seconds
    )
    try:
        for row in images_to_describe(conn, limit):
            key = (row["article_id"], row["position"])
            downloaded = await download_image(client, row["src"])
            await asyncio.sleep(delay)
            if isinstance(downloaded, str):
                _save(conn, key, status="skipped", error=downloaded)
                report.skipped += 1
                continue
            data, mime = downloaded
            try:
                desc, t_in, t_out, model = await describe_one(
                    llm, system, build_prompt(row), ImageInput(data, mime)
                )
            except RateLimited as exc:
                report.stopped_reason = f"rate limit / quota reached: {exc}"
                break  # leave the rest for the next run
            except Exception as exc:
                _save(conn, key, status="failed", error=f"{type(exc).__name__}: {str(exc)[:200]}")
                report.failed += 1
                continue
            _save(
                conn, key, status="done", description=desc.as_search_text(),
                description_json=desc.model_dump_json(), model=model, tokens=(t_in, t_out),
            )
            report.described += 1
            report.not_useful += 0 if desc.useful else 1
            report.input_tokens += t_in
            report.output_tokens += t_out
    finally:
        if own_client:
            await client.aclose()
    return report


def _save(
    conn: sqlite3.Connection,
    key: tuple[str, int],
    *,
    status: str,
    error: str | None = None,
    description: str | None = None,
    description_json: str | None = None,
    model: str | None = None,
    tokens: tuple[int, int] = (0, 0),
) -> None:
    with conn:
        conn.execute(
            "UPDATE images SET description=?, description_json=?, description_model=?,"
            " description_prompt=?, description_status=?, description_error=?, input_tokens=?,"
            " output_tokens=?, described_at=? WHERE article_id=? AND position=?",
            (
                description, description_json, model, PROMPT_VERSION, status, error, tokens[0],
                tokens[1], datetime.now(UTC).isoformat(timespec="seconds"), key[0], key[1],
            ),
        )
