"""Answer a question from the help center, with citations, or hand it to a human.

Pipeline:
  1. Search the index for the best passages (vector search, top k).
  2. Relevance gate: if even the best passage is far from the question (score < MIN_RELEVANCE),
     do not call the model at all -> insufficient_evidence + escalation. Cheap and safe.
  3. Ask the model, with numbered SOURCES and the versioned prompt.
  4. Check the reply: it must be valid JSON in the ModelAnswer shape (one retry if not), and it may
     only cite sources that exist. An "answered" reply with no valid citation is downgraded to
     insufficient_evidence: an answer we cannot trace to a source is not shown as fact.
  5. Return only the cited sources and their screenshots; escalate if not fully answered.
  6. Log the query (status, model, prompt version, tokens, time) for evals and audit.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from ..llm import LLM, LLMResult
from ..retrieval.search import Searcher, SearchHit
from .escalations import create_escalation
from .models import ImageRef, ModelAnswer, QueryRequest, QueryResponse, SourceRef

PROMPT_VERSION = "answer_v2"
PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
MIN_RELEVANCE = 0.60  # measured: answerable questions scored >= 0.71, off-topic ones 0.49-0.58

LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_log (
    request_id     TEXT PRIMARY KEY,
    at             TEXT NOT NULL,
    question       TEXT NOT NULL,
    status         TEXT NOT NULL,
    model          TEXT,
    prompt_version TEXT NOT NULL,
    top_relevance  REAL,
    cited          TEXT NOT NULL,     -- JSON list of cited article ids
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    latency_ms     INTEGER NOT NULL,
    retries        INTEGER NOT NULL,
    escalation_id  INTEGER
);
"""

NOT_COVERED = "The help center does not cover this question, so it has been passed to a human expert."
NOT_COVERED_NO_TASK = "The help center does not cover this question."  # when the caller wants no expert task


# "This feature was removed" often stands in another section than the one search finds.
NOTICE = re.compile(
    r"(?:has|have) been (?:removed|discontinued|deprecated|retired)"
    r"|no longer (?:available|supported|offered|possible)|\bnot supported\b",
    re.IGNORECASE,
)
MAX_NOTICES = 2


def add_notices(conn: sqlite3.Connection, hits: list[SearchHit]) -> list[SearchHit]:
    """Add the removal notices of the articles that were found, so the answer cannot miss them."""
    have = {h.chunk_id for h in hits}
    extra: list[SearchHit] = []
    for hit in {h.article_id: h for h in reversed(hits)}.values():  # the best hit of each article
        for row in conn.execute(
            "SELECT chunk_id, section, text, image_positions FROM chunks WHERE article_id=? ORDER BY position",
            (hit.article_id,),
        ):
            if row["chunk_id"] not in have and NOTICE.search(f"{row['section']} {row['text']}"):
                extra.append(replace(hit, chunk_id=row["chunk_id"], section=row["section"], text=row["text"],
                                     image_positions=tuple(json.loads(row["image_positions"]))))
    extra.sort(key=lambda h: -h.score)
    return hits + extra[:MAX_NOTICES]


def load_prompt(version: str = PROMPT_VERSION) -> str:
    return (PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8")


def format_sources(hits: list[SearchHit]) -> str:
    blocks = []
    for i, hit in enumerate(hits, start=1):
        kind = "Expert answer (approved by support team)" if hit.article_id.startswith("expert-") else "Article"
        blocks.append(
            f'<source label="S{i}" type="{kind}" title="{hit.title}" section="{hit.section}">\n'
            f"{hit.text}\n</source>"
        )
    return "\n\n".join(blocks)


def build_prompt(request: QueryRequest, hits: list[SearchHit]) -> str:
    parts = [f"SOURCES:\n{format_sources(hits)}"]
    if request.context:
        parts.append(
            "BACKGROUND (from the person asking; not a source of product facts):\n"
            f"<background>\n{request.context}\n</background>"
        )
    parts.append(f"QUESTION:\n{request.question}")
    return "\n\n".join(parts)


def parse_model_reply(text: str) -> ModelAnswer:
    """Accept a JSON object, optionally wrapped in ```json fences. Raises ValueError if invalid."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in reply")
    try:
        return ModelAnswer.model_validate(json.loads(cleaned[start : end + 1]))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(str(exc)) from exc


class AnswerService:
    def __init__(self, conn: sqlite3.Connection, searcher: Searcher, llm: LLM) -> None:
        self.conn, self.searcher, self.llm = conn, searcher, llm
        self.system_prompt = load_prompt()
        conn.executescript(LOG_SCHEMA)

    async def answer(self, request: QueryRequest) -> QueryResponse:
        request_id = uuid.uuid4().hex[:12]
        start = time.perf_counter()
        hits = self.searcher.search(request.question, method="vector", k=request.k)
        top = hits[0].score if hits else None

        if not hits or (top is not None and top < MIN_RELEVANCE):
            return self._finish(
                request, request_id, start, hits, status="insufficient_evidence", answer=NOT_COVERED,
                missing="No help-center passage is close to this question.", cited=[], result=None,
                retries=0, reason=f"low relevance (best={top:.2f})" if top is not None else "no results",
            )

        hits = add_notices(self.conn, hits)
        prompt = build_prompt(request, hits)
        result, parsed, retries = await self._ask(prompt)
        if parsed is None:
            return self._finish(
                request, request_id, start, hits, status="insufficient_evidence", answer=NOT_COVERED,
                missing="The model did not return a valid answer.", cited=[], result=result,
                retries=retries, reason="invalid model output after retry",
            )

        valid_labels = {f"S{i}" for i in range(1, len(hits) + 1)}
        cited_labels = [c for c in dict.fromkeys(parsed.citations) if c in valid_labels]
        # Also accept citations written only inside the text, e.g. "... [S2]".
        for label in re.findall(r"\[(S\d+)\]", parsed.answer):
            if label in valid_labels and label not in cited_labels:
                cited_labels.append(label)
        cited = [hits[int(label[1:]) - 1] for label in cited_labels]

        status = parsed.status
        answer, reason = parsed.answer, ""
        if status != "insufficient_evidence" and not cited:
            status, answer, reason = "insufficient_evidence", NOT_COVERED, "answer had no valid citation"
        elif status == "insufficient_evidence":
            answer, reason = NOT_COVERED, "model found the sources insufficient"
        elif status == "partial":
            reason = f"partial answer; missing: {parsed.missing or 'unspecified'}"

        return self._finish(
            request, request_id, start, hits, status=status, answer=answer, missing=parsed.missing,
            cited=list(zip(cited_labels, cited, strict=True)), result=result, retries=retries,
            reason=reason,
        )

    async def _ask(self, prompt: str) -> tuple[LLMResult | None, ModelAnswer | None, int]:
        """Call the model; if the reply is not valid JSON, retry once with the error."""
        result = await self.llm.generate(self.system_prompt, prompt)
        try:
            return result, parse_model_reply(result.text), 0
        except ValueError as exc:
            retry_prompt = (
                f"{prompt}\n\nYour previous reply was not valid: {exc}. "
                "Reply again with ONLY the JSON object in the required shape."
            )
            retry = await self.llm.generate(self.system_prompt, retry_prompt)
            merged = LLMResult(
                retry.text, retry.model, result.input_tokens + retry.input_tokens,
                result.output_tokens + retry.output_tokens, result.latency_ms + retry.latency_ms,
            )
            try:
                return merged, parse_model_reply(retry.text), 1
            except ValueError:
                return merged, None, 1

    def _finish(
        self,
        request: QueryRequest,
        request_id: str,
        start: float,
        hits: list[SearchHit],
        *,
        status: str,
        answer: str,
        missing: str | None,
        cited: list[tuple[str, SearchHit]],
        result: LLMResult | None,
        retries: int,
        reason: str,
    ) -> QueryResponse:
        needs_human = status != "answered"
        escalation_id = None
        if needs_human and request.create_escalation:
            escalation_id = create_escalation(
                self.conn, request.question, reason, [h.chunk_id for h in hits[:5]]
            )

        if answer == NOT_COVERED and escalation_id is None:
            answer = NOT_COVERED_NO_TASK

        sources = [
            SourceRef(
                label=label, article_id=h.article_id, title=h.title, url=h.url, section=h.section,
                relevance=round(h.score, 3), expert_answer=h.article_id.startswith("expert-"),
            )
            for label, h in cited
        ]
        latency_ms = int((time.perf_counter() - start) * 1000)
        response = QueryResponse(
            request_id=request_id, status=status, answer=answer,  # type: ignore[arg-type]
            missing=missing if status != "answered" else None, sources=sources,
            images=self._images(cited), needs_human=needs_human, escalation_id=escalation_id,
            top_relevance=round(hits[0].score, 3) if hits else None,
            model=result.model if result else None, prompt_version=PROMPT_VERSION,
            input_tokens=result.input_tokens if result else 0,
            output_tokens=result.output_tokens if result else 0, latency_ms=latency_ms,
        )
        with self.conn:
            self.conn.execute(
                "INSERT INTO query_log VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    request_id, datetime.now(UTC).isoformat(timespec="seconds"), request.question,
                    status, response.model, PROMPT_VERSION, response.top_relevance,
                    json.dumps([s.article_id for s in sources]), response.input_tokens,
                    response.output_tokens, latency_ms, retries, escalation_id,
                ),
            )
        return response

    def _images(self, cited: list[tuple[str, SearchHit]]) -> list[ImageRef]:
        images: list[ImageRef] = []
        for _, hit in cited:
            for pos in hit.image_positions:
                row = self.conn.execute(
                    "SELECT src, section, description FROM images WHERE article_id=? AND position=?",
                    (hit.article_id, pos),
                ).fetchone()
                if row:
                    images.append(
                        ImageRef(article_id=hit.article_id, position=pos, src=row["src"],
                                 section=row["section"], description=row["description"])
                    )
        return images
