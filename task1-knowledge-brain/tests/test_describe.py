"""Tests for screenshot descriptions. Images are served by a fake web server and the vision
model is a fake, so no internet or API key is needed."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from kb.config import Settings
from kb.db import connect
from kb.llm import ImageInput, LLMResult
from kb.multimodal import describe as describe_mod
from kb.multimodal.describe import ImageDescription, describe_images

PNG = b"\x89PNG" + b"0" * 4000


class FakeVisionLLM:
    def __init__(self, replies: list[object]) -> None:
        self.replies = replies
        self.calls = 0

    async def generate(self, system: str, prompt: str, images: list[ImageInput] | None = None) -> LLMResult:
        self.calls += 1
        assert images and images[0].mime_type == "image/png"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return LLMResult(str(reply), "fake-vision", 1500, 300, 5)


class FakeAPIError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"HTTP {code}")
        self.code = code


GOOD = json.dumps({"useful": True, "description": "IP Blocker screen.", "visible_text": ["Add", "IP Address"], "uncertain": None})


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(describe_mod, "EVAL_QUESTIONS", tmp_path / "none.jsonl")
    monkeypatch.setattr(describe_mod.asyncio, "sleep", _no_sleep)
    settings = replace(Settings(), data_dir=tmp_path)
    conn = connect(settings.db_path)
    conn.execute(
        "INSERT INTO articles (article_id, url, title, body_text, content_hash, ingested_at, active)"
        " VALUES ('1', 'u', 'Block IP', 'text', 'h', 'now', 1)"
    )
    for pos, src in enumerate(["https/img/ok.png", "https/img/icon.png", "https/img/page.html"], start=1):
        conn.execute(
            "INSERT INTO images (article_id, position, src, section) VALUES ('1', ?, ?, 'Steps')",
            (pos, "https://cdn.example.com/" + src.split("/")[-1]),
        )
    conn.commit()
    return conn, settings


async def _no_sleep(_: float) -> None:
    return None


def handler(request: httpx.Request) -> httpx.Response:
    name = request.url.path.rsplit("/", 1)[-1]
    if name == "ok.png":
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
    if name == "icon.png":
        return httpx.Response(200, content=b"\x89PNG tiny", headers={"content-type": "image/png"})
    return httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})


def run(conn, settings, llm):  # type: ignore[no-untyped-def]
    async def go():  # type: ignore[no-untyped-def]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await describe_images(conn, settings, llm, limit=None, client=client, delay_seconds=0)

    return asyncio.run(go())


def test_describes_real_screenshots_and_skips_icons_and_non_images(setup) -> None:  # type: ignore[no-untyped-def]
    conn, settings = setup
    report = run(conn, settings, FakeVisionLLM([GOOD]))
    assert (report.described, report.skipped, report.failed) == (1, 2, 0)
    row = conn.execute("SELECT * FROM images WHERE position=1").fetchone()
    assert row["description"] == "IP Blocker screen. Visible labels: Add; IP Address."
    assert row["description_prompt"] == "image_v1" and row["input_tokens"] == 1500


def test_busy_provider_is_retried(setup) -> None:  # type: ignore[no-untyped-def]
    conn, settings = setup
    llm = FakeVisionLLM([FakeAPIError(503), GOOD])
    assert run(conn, settings, llm).described == 1 and llm.calls == 2


def test_quota_exhausted_stops_cleanly_and_resumes_later(setup) -> None:  # type: ignore[no-untyped-def]
    conn, settings = setup
    report = run(conn, settings, FakeVisionLLM([FakeAPIError(429)] * 3))
    assert "rate limit" in report.stopped_reason and report.described == 0
    # Next run (e.g. tomorrow) picks the same image up again.
    assert run(conn, settings, FakeVisionLLM([GOOD])).described == 1


def test_already_described_images_are_not_paid_for_twice(setup) -> None:  # type: ignore[no-untyped-def]
    conn, settings = setup
    run(conn, settings, FakeVisionLLM([GOOD]))
    llm = FakeVisionLLM([])
    run(conn, settings, llm)
    assert llm.calls == 0


def test_unclear_screenshot_keeps_its_uncertainty() -> None:
    desc = ImageDescription(useful=True, description="Settings page.", uncertain="small text at bottom")
    assert "(Unclear: small text at bottom)" in desc.as_search_text()
