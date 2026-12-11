"""One door to every language model.

The rest of the code calls `get_llm().generate(...)` and never knows which
company's model answered. Switch with LLM_PROVIDER in .env:
  gemini    -> Google Gemini (free tier, used while building)
  anthropic -> Claude (used for final evals and the demo)

Every call returns token counts and time taken, so EVALS.md can report
real cost and speed instead of guesses.
"""

from __future__ import annotations

import base64
import os
import time
from dataclasses import dataclass
from typing import Protocol

from .config import settings


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    mime_type: str  # e.g. "image/png"


class LLM(Protocol):
    async def generate(
        self, system: str, prompt: str, images: list[ImageInput] | None = None
    ) -> LLMResult: ...


class GeminiLLM:
    def __init__(self, model: str) -> None:
        from google import genai  # imported here so Claude-only users don't need it

        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is missing from .env")
        self._client = genai.Client(api_key=key)
        self.model = model

    async def generate(
        self, system: str, prompt: str, images: list[ImageInput] | None = None
    ) -> LLMResult:
        from google.genai import types

        parts: list[types.Part] = [
            types.Part.from_bytes(data=img.data, mime_type=img.mime_type) for img in images or []
        ]
        parts.append(types.Part.from_text(text=prompt))
        start = time.perf_counter()
        resp = await self._client.aio.models.generate_content(
            model=self.model,
            contents=[types.Content(role="user", parts=parts)],
            config=types.GenerateContentConfig(system_instruction=system, temperature=0),
        )
        usage = resp.usage_metadata
        return LLMResult(
            text=resp.text or "",
            model=self.model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(usage.candidates_token_count or 0) if usage else 0,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )


class ClaudeLLM:
    def __init__(self, model: str) -> None:
        from anthropic import AsyncAnthropic

        if not os.getenv("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY is missing from .env")
        self._client = AsyncAnthropic()
        self.model = model

    async def generate(
        self, system: str, prompt: str, images: list[ImageInput] | None = None
    ) -> LLMResult:
        content: list[dict[str, object]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": img.mime_type,
                    "data": base64.b64encode(img.data).decode(),
                },
            }
            for img in images or []
        ]
        content.append({"type": "text", "text": prompt})
        start = time.perf_counter()
        resp = await self._client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": content}],  # type: ignore[typeddict-item]
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        return LLMResult(
            text=text,
            model=self.model,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )


def get_llm(provider: str | None = None, model: str | None = None) -> LLM:
    provider = (provider or settings.llm_provider).lower()
    if provider == "gemini":
        return GeminiLLM(model or settings.gemini_model)
    if provider == "anthropic":
        return ClaudeLLM(model or settings.anthropic_model)
    raise ValueError(f"Unknown LLM_PROVIDER: {provider!r} (use 'gemini' or 'anthropic')")
