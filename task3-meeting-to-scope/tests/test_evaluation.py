"""The grader must catch each kind of mistake; otherwise its score means nothing."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from scoper.evaluation import EVAL_DIR, baseline_scope, grade_followup, grade_meeting, grade_product, summarise, transcript_of
from scoper.knowledge import KBAnswer, KBSource
from scoper.models import ChangeOut, ConsultantOut, Notes, Verdict
from scoper.transcript import parse_transcript

from .fakes import item

CASES = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf8"))
EMPTY = Notes(heard=[], facts=[])


def consultant(*items: dict[str, Any], questions: tuple[str, ...] = ()) -> ConsultantOut:
    return ConsultantOut.model_validate({"summary": "s", "items": list(items), "questions": [{"question": q, "why": "w"} for q in questions]})


def test_enough_valid_cases() -> None:
    graded = [c for stage in ("meetings", "followups", "product") for c in CASES[stage]]
    assert len(graded) >= 20 and len({c["id"] for c in graded}) == len(graded)
    assert sum(c["split"] == "holdout" for c in graded) == 10
    assert len(baseline_scope(CASES["baseline"]).items) == 5
    for c in CASES["meetings"] + CASES["followups"]:
        turns = parse_transcript(transcript_of(c))
        if c["id"] == "M09":
            assert sum(len(t.text.split()) for t in turns) > 4500
        for pattern in c.get("asks", []) if c["id"] != "M10" else []:  # a label nobody said is unfair (M10 has typos)
            assert re.search(pattern, " ".join(t.text for t in turns), re.I), (c["id"], pattern)


def test_meeting_grader() -> None:
    case = {"asks": ["map"], "dropped": ["blog"], "not_items": ["crypto"], "not_must": ["podcast"], "questions": ["speed"], "max_items": 2}
    assert grade_meeting(case, EMPTY, consultant(item("Map", ["Q1"]), questions=("Which speed?",)), []) == []
    bad = consultant(item("Blog", ["Q1"]), item("Crypto", ["Q2"]), item("Podcast", ["Q3"]))
    wrong = " ".join(grade_meeting(case, EMPTY, bad, ["Q4 lost"]))
    for part in ("missing: map", "dropped by the client", "invented item", "only an idea", "question not asked", "3 items", "Q4 lost"):
        assert part in wrong


def change(kind: str, base: str | None, title: str = "Shop") -> dict[str, Any]:
    return {"kind": kind, "baseline_item": base, "what_changed": title, "item": None if kind in ("removed", "already_covered") else item(title, ["Q1"]), "covers": ["Q1"]}


@pytest.mark.parametrize(("changes", "expected"), [
    ([change("new", None)], ""),
    ([change("new", None), change("clarified", "R1")], ""),
    ([change("clarified", "R1", "Shop")], "missing: new"),
    ([change("new", None), change("changed", "R1")], "touched R1"),
    ([change("new", None), change("new", None, "Forum")], "2 new items"),
])
def test_followup_grader(changes: list[dict[str, Any]], expected: str) -> None:
    case = {"changes": [{"kinds": ["new"], "item": None, "about": "shop"}], "untouched": ["R1"], "max_new": 1}
    wrong = " ".join(grade_followup(case, ChangeOut.model_validate({"summary": "s", "changes": changes}), []))
    assert expected in wrong and bool(expected) == bool(wrong)


def test_product_grader() -> None:
    case = {"solutions": ["existing_setting"], "articles": ["1"]}
    right = [KBAnswer(status="answered", answer="", sources=[KBSource(article_id="1", title="", url="")])]
    assert grade_product(case, Verdict(item_id="R1", solution="existing_setting", explanation="x"), right) == []
    assert len(grade_product(case, Verdict(item_id="R1", solution="custom", explanation="x"), [])) == 2


def test_errors_are_not_counted_as_wrong_answers() -> None:
    row = {"stage": "product", "wrong": [], "error": None, "calls": 1, "tokens_in": 1, "tokens_out": 1, "seconds": 1}
    summary = summarise({"P01": row, "P02": {**row, "error": "quota"}})
    assert summary["product"]["pass_pct"] == 100 and summary["not_graded"] == ["P02"]
