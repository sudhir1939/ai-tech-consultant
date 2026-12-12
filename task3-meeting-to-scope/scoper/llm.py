"""One door to every language model, plus JSON replies that are checked before anyone uses them."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class ModelUnavailable(RuntimeError):
    """The model cannot be reached or the quota is used up. The run is paused and can be resumed."""


class BadModelOutput(RuntimeError):
    """The model answered twice, but not in the shape we need."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class LLM(Protocol):
    model: str

    async def generate(self, system: str, prompt: str) -> LLMResult: ...


@dataclass
class Usage:
    """What one pipeline step cost. Saved with the step."""

    model: str = ""
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, r: LLMResult) -> None:
        self.model = r.model
        self.calls += 1
        self.input_tokens += r.input_tokens
        self.output_tokens += r.output_tokens


class GeminiLLM:
    def __init__(self, model: str) -> None:
        from google import genai

        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise ModelUnavailable("GEMINI_API_KEY is missing from .env")
        self._client = genai.Client(api_key=key)
        self.model = model

    async def generate(self, system: str, prompt: str) -> LLMResult:
        from google.genai import types

        resp = await self._client.aio.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system, temperature=0, response_mime_type="application/json"
            ),
        )
        usage = resp.usage_metadata
        return LLMResult(
            text=resp.text or "",
            model=self.model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(usage.candidates_token_count or 0) if usage else 0,
        )


class ClaudeLLM:
    def __init__(self, model: str) -> None:
        from anthropic import AsyncAnthropic

        if not os.getenv("ANTHROPIC_API_KEY"):
            raise ModelUnavailable("ANTHROPIC_API_KEY is missing from .env")
        self._client = AsyncAnthropic()
        self.model = model

    async def generate(self, system: str, prompt: str) -> LLMResult:
        resp = await self._client.messages.create(
            model=self.model, max_tokens=8000, system=system, messages=[{"role": "user", "content": prompt}]
        )
        return LLMResult(
            text="".join(b.text for b in resp.content if b.type == "text"),
            model=self.model,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
        )


_TRANSIENT = re.compile(
    r"429|RESOURCE_EXHAUSTED|rate.?limit|overloaded|\b50[0234]\b|\b529\b|UNAVAILABLE|timed? ?out|connect|disconnected", re.I
)


@dataclass
class ReliableLLM:
    """Wraps a model: keeps under the per-minute limit and retries temporary failures."""

    inner: LLM
    requests_per_minute: int = 8
    waits: tuple[float, ...] = (5, 30, 60)
    _next_slot: float = field(default=0.0, init=False)

    @property
    def model(self) -> str:
        return self.inner.model

    async def generate(self, system: str, prompt: str) -> LLMResult:
        last = ""
        for wait in (*self.waits, None):
            await self._take_slot()
            try:
                return await self.inner.generate(system, prompt)
            except Exception as exc:
                last = f"{type(exc).__name__}: {exc}"
                if not _TRANSIENT.search(last):
                    raise
                # A used-up DAILY quota does not come back in a minute: stop now, resume later.
                if wait is None or "PerDay" in last:
                    break
                await asyncio.sleep(wait)
        if "PerDay" in last:
            raise ModelUnavailable(f"The daily request limit of {self.model} is used up. Continue after it resets.")
        raise ModelUnavailable(last[:300])

    async def _take_slot(self) -> None:
        if self.requests_per_minute <= 0:
            return
        now = time.monotonic()
        slot = max(now, self._next_slot)
        self._next_slot = slot + 60 / self.requests_per_minute
        await asyncio.sleep(slot - now)


def create_llm(provider: str, model: str) -> LLM:
    if provider == "gemini":
        return GeminiLLM(model)
    if provider == "anthropic":
        return ClaudeLLM(model)
    raise ValueError(f"Unknown provider {provider!r} (use 'gemini' or 'anthropic')")


def extract_json(text: str) -> object:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start : end + 1])


async def ask_json(
    llm: LLM, system: str, prompt: str, schema: type[T], usage: Usage, check: Callable[[T], list[str]] | None = None
) -> tuple[T, list[str]]:
    """Ask for JSON, validate the shape, then run `check` (our own rules: nothing forgotten, ids exist...).

    If something is wrong the model gets one more try with the exact problem. A wrong shape after
    that is an error. Rule problems that remain are returned, so a human sees them as warnings.
    """
    problems: list[str] = []
    value: T | None = None
    for attempt in (1, 2):
        retry = f"\n\nYour previous reply had problems. Fix them and reply with the full JSON again:\n- " + "\n- ".join(problems)
        result = await llm.generate(system, prompt if attempt == 1 else prompt + retry)
        usage.add(result)
        try:
            value = schema.model_validate(extract_json(result.text))
        except (ValueError, ValidationError) as exc:
            problems = [f"invalid JSON or shape: {str(exc)[:600]}"]
            continue
        problems = check(value) if check else []
        if not problems:
            return value, []
    if value is None:
        raise BadModelOutput(problems[0])
    return value, problems
