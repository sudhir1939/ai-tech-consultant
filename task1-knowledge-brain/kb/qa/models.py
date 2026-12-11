"""Typed shapes for questions and answers. The API uses these exact classes, so the
documentation (/docs) always matches the code."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Status = Literal["answered", "partial", "insufficient_evidence"]


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=2000, description="The question, in plain language.")
    context: str | None = Field(
        default=None,
        max_length=4000,
        description="Optional background (e.g. the customer's email). Used to understand the "
        "question, never treated as a source of product facts.",
    )
    k: int = Field(default=8, ge=1, le=20, description="How many search results the model reads.")
    create_escalation: bool = Field(
        default=True, description="If the answer is not found, open a task for a human expert."
    )


class SourceRef(BaseModel):
    label: str = Field(description="Label used in the answer text, e.g. 'S1'.")
    article_id: str
    title: str
    url: str
    section: str
    relevance: float = Field(description="Cosine similarity of the passage to the question (0-1). "
                             "Useful for ranking; NOT a calibrated probability.")
    expert_answer: bool = Field(description="True if this came from an approved human expert answer.")


class ImageRef(BaseModel):
    article_id: str
    position: int
    src: str
    section: str | None
    description: str | None


class QueryResponse(BaseModel):
    request_id: str
    status: Status
    answer: str
    missing: str | None = None
    sources: list[SourceRef] = Field(description="Only sources the answer actually cites.")
    images: list[ImageRef] = Field(description="Screenshots from the cited passages.")
    needs_human: bool = Field(description="True when a human should check or answer this.")
    escalation_id: int | None = None
    top_relevance: float | None = Field(description="Relevance of the best search result.")
    model: str | None = Field(description="Model that wrote the answer; null if no model was called.")
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int


class ModelAnswer(BaseModel):
    """What we require the language model to return (checked, not trusted)."""

    status: Status
    answer: str = Field(min_length=1)
    citations: list[str] = Field(default_factory=list)
    missing: str | None = None
