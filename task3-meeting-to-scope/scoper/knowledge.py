"""Client for the Knowledge Brain API (Task 1). Task 3 gets product facts only through this."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import BaseModel, ValidationError


class KnowledgeUnavailable(RuntimeError):
    """Task 1 is down. The run is paused: guessing would price a free setting as custom code."""


class KBSource(BaseModel):
    article_id: str
    title: str
    url: str


class KBAnswer(BaseModel):
    status: str  # answered | partial | insufficient_evidence
    answer: str
    missing: str | None = None
    sources: list[KBSource] = []


class KnowledgeClient:
    def __init__(
        self, base_url: str, api_key: str = "", timeout: float = 60, concurrency: int = 2,
        retry_wait: float = 20, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=timeout, transport=transport, headers={"X-API-Key": api_key} if api_key else {}
        )
        self._limit = asyncio.Semaphore(concurrency)
        self._retry_wait = retry_wait

    async def ask(self, question: str, context: str = "") -> KBAnswer:
        body = {
            "question": question[:2000],
            "context": context[:4000] or None,
            "create_escalation": False,  # "can it do X?" from a sales meeting is not a help-center gap
        }
        last = ""
        async with self._limit:
            for attempt in (1, 2, 3):
                try:
                    resp = await self._http.post("/query", json=body)
                    if resp.status_code < 500 and resp.status_code != 429:
                        resp.raise_for_status()
                        return KBAnswer.model_validate(resp.json())
                    last = f"HTTP {resp.status_code}"
                except httpx.TransportError as exc:
                    last = f"{type(exc).__name__}: {exc}"
                except (httpx.HTTPStatusError, ValidationError, ValueError) as exc:
                    raise KnowledgeUnavailable(f"unexpected reply: {str(exc)[:200]}") from exc
                if attempt < 3:
                    await asyncio.sleep(self._retry_wait * attempt)
        raise KnowledgeUnavailable(last)

    async def close(self) -> None:
        await self._http.aclose()
