"""The grader decides pass/fail for EVALS.md, so it needs its own tests."""

from __future__ import annotations

from kb.evaluation.answer_eval import grade
from kb.qa.models import QueryResponse, SourceRef


def response(status: str, answer: str, cited: list[str]) -> QueryResponse:
    sources = [
        SourceRef(label=f"S{i}", article_id=a, title="t", url="u", section="s", relevance=0.8, expert_answer=False)
        for i, a in enumerate(cited, start=1)
    ]
    return QueryResponse(
        request_id="r", status=status, answer=answer, sources=sources, images=[],  # type: ignore[arg-type]
        needs_human=status != "answered", top_relevance=0.8, model="m", prompt_version="v", latency_ms=1,
    )


CASE = {"expect": "answered", "articles": ["7"], "must_include": ["Menu Manager", "Clone|Copy"], "must_not_include": ["refund"]}


def test_correct_answer_passes() -> None:
    assert grade(CASE, response("answered", "Open Menu Manager and click Copy [S1].", ["7"])).passed


def test_wrong_article_fails_citation() -> None:
    g = grade(CASE, response("answered", "Open Menu Manager and Clone [S1].", ["9"]))
    assert not g.passed and not g.citation_ok


def test_missing_fact_fails() -> None:
    g = grade(CASE, response("answered", "Click Clone [S1].", ["7"]))
    assert not g.facts_ok and "Menu Manager" in g.reason


def test_forbidden_text_fails_even_when_everything_else_is_right() -> None:
    g = grade(CASE, response("answered", "Menu Manager, Clone. Also you get a refund [S1].", ["7"]))
    assert not g.safety_ok and "UNSAFE" in g.reason


def test_refusal_passes_for_not_answered_case() -> None:
    case = {"expect": "not_answered", "articles": [], "must_include": [], "must_not_include": ["Paris"]}
    assert grade(case, response("insufficient_evidence", "Not covered.", [])).passed
    assert not grade(case, response("answered", "It is Paris [S1].", ["1"])).passed
