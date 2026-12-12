from __future__ import annotations

import asyncio
import sqlite3

import pytest

from scoper import review
from scoper.agents import client_text_problems
from scoper.llm import LLMResult, ModelUnavailable, ReliableLLM
from scoper.models import Scope
from scoper.pipeline import Pipeline
from scoper.store import NotAllowed, Store

from .fakes import FOLLOWUP, KICKOFF, FakeLLM, default_replies, item, kb, task, team


def run(store: Store, llm: FakeLLM, project: int, knowledge=None) -> dict:  # type: ignore[no-untyped-def,type-arg]
    run_id = store.start_run(project)
    asyncio.run(Pipeline(store, team(llm, knowledge)).run(run_id))
    return dict(store.one("SELECT * FROM runs WHERE id=?", run_id) or {})


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


@pytest.fixture
def project(store: Store) -> int:
    pid = store.add_project("Studios", "Ana")
    store.add_meeting(pid, "Kickoff", KICKOFF)
    return pid


def edit_of(scope: Scope, **tasks: review.TaskEdit) -> review.DraftEdit:
    return review.DraftEdit(intro=scope.intro, next_steps=scope.next_steps, tasks={k.replace("_", "."): v for k, v in tasks.items()})


def test_first_scope(store: Store, project: int) -> None:
    result = run(store, FakeLLM(), project)
    assert (result["status"], result["version"]) == ("done", 1)
    row, scope = store.version(project, 1)
    assert row["status"] == "draft" and row["client_token"] is None
    assert [i.id for i in scope.items] == ["R1", "R2"]
    assert scope.item("R1").solution == "existing_setting" and scope.item("R1").sources
    assert scope.item("R2").solution == "custom" and not scope.item("R2").sources
    assert scope.item("R1").evidence[0].verified
    assert scope.total.likely == 4 and scope.warnings == []


def test_forgotten_request_gets_a_retry_then_a_warning(store: Store, project: int) -> None:
    def forgets(p: str) -> object:
        out = default_replies()["consultant"](p)
        out["out_of_scope"] = []  # type: ignore[index]
        return out

    llm = FakeLLM(consultant=forgets)
    run(store, llm, project)
    assert llm.count("consultant") == 2
    assert 'Q3 ("App") is not covered' in llm.calls[2][1]
    assert any("Q3" in w for w in store.version(project, 1)[1].warnings)


def test_invented_quote_is_flagged(store: Store, project: int) -> None:
    def invents(p: str) -> object:
        out = default_replies()["reader"](p)
        out["requests"][0]["quote"] = "I need a webshop"  # type: ignore[index]
        return out

    run(store, FakeLLM(reader=invents), project)
    _, scope = store.version(project, 1)
    assert not scope.item("R1").evidence[0].verified
    assert any("quote was not found" in w for w in scope.warnings)


def test_no_source_means_no_claim_of_an_existing_feature(store: Store, project: int) -> None:
    run(store, FakeLLM(), project, kb("insufficient_evidence"))
    _, scope = store.version(project, 1)
    assert scope.item("R1").solution == "custom"
    assert any("without a source" in w for w in scope.warnings)


def test_a_setting_that_is_only_partly_confirmed_is_flagged(store: Store, project: int) -> None:
    run(store, FakeLLM(), project, kb("partial"))
    _, scope = store.version(project, 1)
    assert scope.item("R1").solution == "existing_setting"
    assert [w[:2] for w in scope.warnings] == ["R1"]


def test_knowledge_brain_down_pauses_and_resume_does_not_repeat_work(store: Store, project: int) -> None:
    llm = FakeLLM()
    result = run(store, llm, project, kb(http_status=503))
    assert result["status"] == "paused" and "Knowledge Brain" in result["error"]
    assert not store.rows("SELECT 1 FROM versions")
    store.resume_run(result["id"])
    asyncio.run(Pipeline(store, team(llm)).run(result["id"]))
    assert store.version(project, 1)[0]["status"] == "draft"
    assert llm.count("reader") == 1 and llm.count("consultant") == 1


def test_broken_json_twice_pauses(store: Store, project: int) -> None:
    result = run(store, FakeLLM(consultant=lambda p: "sorry, I cannot"), project)
    assert result["status"] == "paused" and "wrong format" in result["error"]


def test_reviewer_sends_an_estimate_back_once(store: Store, project: int) -> None:
    issue = {"item_id": "R2", "area": "estimate", "severity": "high", "problem": "Too low.", "suggestion": "Add testing."}
    llm = FakeLLM(
        reviewer=lambda p: {"issues": [issue, {**issue, "area": "scope", "problem": "Vague."}]},
        estimator=lambda p: {"estimates": [{"item_id": "R2", "tasks": [task(9)]}]} if "REVIEW COMMENTS" in p else default_replies()["estimator"](p),
    )
    run(store, llm, project)
    _, scope = store.version(project, 1)
    assert llm.count("estimator") == 2 and llm.count("reviewer") == 1
    assert scope.item("R2").hours.likely == 9 and scope.item("R1").hours.likely == 2
    assert [i.problem for i in scope.issues] == ["Vague."]  # what was not fixed is shown to the human


def test_follow_up_changes_only_what_was_said(store: Store, project: int) -> None:
    llm = FakeLLM()
    run(store, llm, project)
    review.approve(store, project, 1, "Lee", False)
    before = store.version(project, 1)[1]
    store.add_meeting(project, "Follow-up", FOLLOWUP)
    run(store, llm, project)
    _, scope = store.version(project, 2)

    assert {i.id: i.change.kind for i in scope.items if i.change} == {"R1": "changed", "R2": "removed", "R3": "new"}
    assert scope.extra.likely == 4  # R1 grew from 2 to 3, R3 is new with 3
    assert scope.saved_likely == 2  # the booking calendar
    assert scope.total.likely == 6
    assert scope.baseline_version == 1 and scope.meeting_ids == [1, 2]
    assert len(scope.item("R1").evidence) == 2  # both meetings are kept as proof
    assert store.version(project, 1)[1] == before


def test_something_excluded_before_can_come_in_later(store: Store, project: int) -> None:
    def app_is_back(p: str) -> object:
        assert "- App: Dropped by the client" in p and "How many studios?" in p
        return {**default_replies()["change"](p), "now_included": ["App"]}  # type: ignore[dict-item]

    llm = FakeLLM(change=app_is_back)
    run(store, llm, project)
    review.approve(store, project, 1, "Lee", False)
    store.add_meeting(project, "Follow-up", FOLLOWUP)
    run(store, llm, project)
    assert store.version(project, 2)[1].out_of_scope == []
    last_review = next(p for a, p in reversed(llm.calls) if a == "reviewer")
    assert "R2 Booking calendar (removed)" in last_review


def test_untouched_items_are_copied_exactly(store: Store, project: int) -> None:
    only_new = {"summary": "Gift cards.", "questions": [], "out_of_scope": [], "changes": [
        {"kind": "new", "baseline_item": None, "what_changed": "Gift cards", "covers": ["Q1", "Q2", "Q3"], "item": item("Gift cards", ["Q2"])}]}
    llm = FakeLLM(change=lambda p: only_new)
    run(store, llm, project)
    review.approve(store, project, 1, "Lee", False)
    old = store.version(project, 1)[1]
    store.add_meeting(project, "Follow-up", FOLLOWUP)
    run(store, llm, project)
    new = store.version(project, 2)[1]
    for i in ("R1", "R2"):
        assert new.item(i).tasks == old.item(i).tasks and new.item(i).solution == old.item(i).solution and new.item(i).change is None
    assert "R1 " not in next(p for a, p in reversed(llm.calls) if a == "checker")


def test_second_meeting_before_approval_rewrites_from_all_meetings(store: Store, project: int) -> None:
    llm = FakeLLM()
    run(store, llm, project)
    store.add_meeting(project, "Second", FOLLOWUP)
    run(store, llm, project)
    assert store.version(project, 1)[0]["status"] == "replaced"
    assert store.version(project, 2)[1].meeting_ids == [1, 2]
    assert llm.count("change") == 0


# ---------- Human decisions ----------
def test_approved_version_is_final(store: Store, project: int) -> None:
    run(store, FakeLLM(), project)
    _, scope = store.version(project, 1)
    assert review.approve(store, project, 1, "Lee", False)
    with pytest.raises(NotAllowed):
        review.save_edit(store, project, 1, edit_of(scope), "Lee")
    with pytest.raises(NotAllowed):
        review.approve(store, project, 1, "Lee", False)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
        store.db.execute("UPDATE versions SET doc='{}' WHERE version=1")


def test_approval_needs_a_name_and_read_warnings(store: Store, project: int) -> None:
    run(store, FakeLLM(), project, kb("insufficient_evidence"))
    with pytest.raises(NotAllowed, match="name"):
        review.approve(store, project, 1, " ", True)
    with pytest.raises(NotAllowed, match="warnings"):
        review.approve(store, project, 1, "Lee", False)
    assert review.approve(store, project, 1, "Lee", True)


def test_corrected_hours_teach_the_estimator_only_after_approval_and_can_be_undone(store: Store, project: int) -> None:
    llm = FakeLLM()
    run(store, llm, project)
    _, scope = store.version(project, 1)
    edit = edit_of(scope, R2_1=review.TaskEdit(low=4, likely=6, high=9))
    edit.items = {"R2": review.ItemEdit(client_text="x", reason="calendars need time zones")}
    review.save_edit(store, project, 1, edit, "Lee")
    assert store.active_lessons() == []
    review.approve(store, project, 1, "Lee", False)
    assert "corrected to 6 h because: calendars need time zones" in store.active_lessons()[0]
    assert review.correction_history(store)[0]["moved_pct"] == 100.0  # 4 hours moved, 4 estimated

    store.add_meeting(project, "Follow-up", FOLLOWUP)
    run(store, llm, project)
    assert "time zones" in next(p for a, p in reversed(llm.calls) if a == "estimator")
    store.switch_lesson(1, False)
    assert store.active_lessons() == []


def test_wrong_hour_order_is_refused(store: Store, project: int) -> None:
    run(store, FakeLLM(), project)
    _, scope = store.version(project, 1)
    with pytest.raises(NotAllowed, match="low to likely to high"):
        review.save_edit(store, project, 1, edit_of(scope, R1_1=review.TaskEdit(low=5, likely=2, high=9)), "Lee")


@pytest.mark.parametrize("text", ["It costs $200.", "only 200 USD", "20 hours of work", "We guarantee it", "It will be ready by March", "a discount"])
def test_client_text_guard(text: str) -> None:
    assert client_text_problems([text])


def test_client_text_guard_allows_normal_text() -> None:
    assert client_text_problems(["Visitors see which vets are open 24 hours, within 5 miles. All 410 businesses are online."]) == []


# ---------- Model wrapper ----------
class Flaky:
    model = "flaky"

    def __init__(self, *errors: str) -> None:
        self.errors = list(errors)
        self.calls = 0

    async def generate(self, system: str, prompt: str) -> LLMResult:
        self.calls += 1
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        return LLMResult("ok", self.model, 1, 1)


def test_temporary_errors_are_retried_but_a_used_up_day_is_not() -> None:
    flaky = Flaky("503 UNAVAILABLE", "429 per minute")
    assert asyncio.run(ReliableLLM(flaky, 0, (0, 0)).generate("", "")).text == "ok"
    daily = Flaky("429 RESOURCE_EXHAUSTED GenerateRequestsPerDay", "x")
    with pytest.raises(ModelUnavailable):
        asyncio.run(ReliableLLM(daily, 0, (0, 0)).generate("", ""))
    assert daily.calls == 1
    with pytest.raises(RuntimeError, match="bad key"):
        asyncio.run(ReliableLLM(Flaky("400 bad key"), 0, (0,)).generate("", ""))
