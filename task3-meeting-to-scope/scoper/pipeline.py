"""Runs the team in order and turns their answers into one scope document.

Every finished step is saved. If the model quota or Task 1 fails, the run is paused and
continues later from the same step: nothing is paid for twice and nothing is guessed.

First scope:  Reader -> Consultant     -> Product checker -> Estimator -> Reviewer (-> Estimator once) -> Writer
Follow-up:    Reader -> Change analyst -> the same, but only for new and changed items.
              Code copies all other items from the approved version, so they cannot drift.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from pydantic import BaseModel

from .agents import PROMPT_VERSION, Team
from .knowledge import KnowledgeUnavailable
from .llm import BadModelOutput, ModelUnavailable, Usage
from .models import (
    Change,
    ChangeOut,
    ConsultantOut,
    EstimatorOut,
    Evidence,
    Heard,
    Hours,
    ItemDraft,
    Notes,
    ReviewerOut,
    Scope,
    ScopeItem,
    Source,
    Task,
    Verdict,
    WriterOut,
)
from .store import Store, now
from .transcript import parse_transcript

T = TypeVar("T", bound=BaseModel)


# What a saved step looks like: the agent's answer plus the problems left after its retry.
class Consulted(BaseModel):
    out: ConsultantOut
    problems: list[str]


class Compared(BaseModel):
    out: ChangeOut
    problems: list[str]


class Checked(BaseModel):
    verdicts: list[Verdict]
    sources: dict[str, list[Source]]
    problems: list[str]


class Estimated(BaseModel):
    out: EstimatorOut
    problems: list[str]


class Written(BaseModel):
    out: WriterOut
    problems: list[str]


class Pipeline:
    def __init__(self, store: Store, team: Team) -> None:
        self.store = store
        self.team = team

    async def run(self, run_id: int) -> None:
        """Never raises: the result is the status of the run."""
        try:
            row = self.store.one("SELECT project_id FROM runs WHERE id=?", run_id)
            assert row is not None
            scope = await self._build(run_id)
            self.store.end_run(run_id, "done", version=self.store.add_draft(row["project_id"], scope))
        except ModelUnavailable as exc:
            self.store.end_run(run_id, "paused", f"The AI model is not available right now: {exc}")
        except KnowledgeUnavailable as exc:
            self.store.end_run(run_id, "paused", f"The Knowledge Brain (Task 1) is not available: {exc}")
        except BadModelOutput as exc:
            self.store.end_run(run_id, "paused", f"An agent answered in a wrong format twice: {exc}")
        except Exception as exc:
            self.store.end_run(run_id, "failed", f"{type(exc).__name__}: {exc}")

    async def _step(self, run_id: int, name: str, schema: type[T], work: Callable[[Usage], Awaitable[T]]) -> T:
        saved = self.store.one("SELECT output FROM steps WHERE run_id=? AND name=?", run_id, name)
        if saved:
            return schema.model_validate_json(saved["output"])
        usage, start = Usage(), time.perf_counter()
        value = await work(usage)
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO steps VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, name, value.model_dump_json(), usage.model, usage.calls, usage.input_tokens,
                 usage.output_tokens, int((time.perf_counter() - start) * 1000), now()),
            )
        return value

    async def _build(self, run_id: int) -> Scope:
        run = self.store.one("SELECT * FROM runs WHERE id=?", run_id)
        assert run is not None
        meeting_ids: list[int] = json.loads(run["meeting_ids"])
        meetings = []
        for meeting_id in meeting_ids:
            row = self.store.one("SELECT transcript FROM meetings WHERE id=?", meeting_id)
            assert row is not None
            meetings.append((meeting_id, parse_transcript(row["transcript"])))

        notes = await self._step(run_id, "1 reader", Notes, lambda u: self.team.read(meetings, u))
        if not notes.heard:
            raise ValueError("No client request was found in this transcript. Check that it is the right file.")

        if run["baseline_version"] is None:
            scope = await self._first_scope(run_id, notes)
        else:
            _, baseline = self.store.version(run["project_id"], run["baseline_version"])
            scope = await self._updated_scope(run_id, notes, baseline, run["baseline_version"])
        scope.meeting_ids = [*scope.meeting_ids, *meeting_ids]
        scope.facts = [*scope.facts, *(f for f in notes.facts if f not in scope.facts)]
        scope.prompt_version = PROMPT_VERSION
        scope.warnings += [
            f'{h.id} "{h.title}": the quote was not found in the transcript. Check that the client said it.'
            for h in notes.heard if not h.verified
        ]

        await self._check_and_estimate(run_id, scope, notes)

        async def write(u: Usage) -> Written:
            out, problems = await self.team.write(scope, u)
            return Written(out=out, problems=problems)

        apply_writing(scope, await self._step(run_id, "6 writer", Written, write))
        return scope

    async def _first_scope(self, run_id: int, notes: Notes) -> Scope:
        async def consult(u: Usage) -> Consulted:
            out, problems = await self.team.consult(notes, u)
            return Consulted(out=out, problems=problems)

        done = await self._step(run_id, "2 consultant", Consulted, consult)
        return Scope(
            summary=done.out.summary,
            items=[new_item(f"R{n}", draft, notes.heard) for n, draft in enumerate(done.out.items, 1)],
            questions=done.out.questions,
            assumptions=done.out.assumptions,
            out_of_scope=done.out.out_of_scope,
            warnings=done.problems,
        )

    async def _updated_scope(self, run_id: int, notes: Notes, baseline: Scope, version: int) -> Scope:
        async def compare(u: Usage) -> Compared:
            out, problems = await self.team.compare(notes, baseline, u)
            return Compared(out=out, problems=problems)

        done = await self._step(run_id, "2 change analyst", Compared, compare)
        return apply_changes(baseline, version, done.out, done.problems, notes.heard)

    async def _check_and_estimate(self, run_id: int, scope: Scope, notes: Notes) -> None:
        work = [i for i in scope.items if i.solution == "not_checked" and i.active]
        if not work:
            return

        async def check(u: Usage) -> Checked:
            verdicts, answers, problems = await self.team.check_product(work, u)
            sources = {
                item_id: list({s.url: Source(title=s.title, url=s.url) for a in found for s in a.sources}.values())
                for item_id, found in answers.items()
            }
            return Checked(verdicts=verdicts, sources=sources, problems=problems)

        checked = await self._step(run_id, "3 product checker", Checked, check)
        scope.warnings += checked.problems
        by_id = {i.id: i for i in work}
        for v in checked.verdicts:
            if item := by_id.get(v.item_id):
                item.solution, item.solution_note = v.solution, v.explanation
                uses_feature = v.solution in ("existing_setting", "setting_plus_custom")
                item.sources = checked.sources.get(item.id, []) if uses_feature else []

        lessons = self.store.active_lessons()

        async def estimate(u: Usage, items: list[ScopeItem], comments: list[str]) -> Estimated:
            out, problems = await self.team.estimate(items, u, lessons, comments)
            return Estimated(out=out, problems=problems)

        first = await self._step(run_id, "4 estimator", Estimated, lambda u: estimate(u, work, []))
        apply_estimates(work, first.out)
        review = await self._step(run_id, "5 reviewer", ReviewerOut, lambda u: self.team.review(scope, notes, u))

        # The reviewer may send estimates back, once. Everything else goes to the human.
        redo = [x for x in review.issues if x.area == "estimate" and x.severity == "high" and x.item_id in by_id]
        if redo:
            again = [i for i in work if i.id in {x.item_id for x in redo}]
            comments = [f"{x.item_id}: {x.problem} {x.suggestion}" for x in redo]
            second = await self._step(
                run_id, "5b estimator again", Estimated, lambda u: estimate(u, again, comments)
            )
            apply_estimates(again, second.out)
            scope.warnings += second.problems
        scope.issues = [x for x in review.issues if x not in redo]
        scope.warnings += hour_warnings(work)


# ---------- Plain code: assembling the document ----------
def new_item(item_id: str, draft: ItemDraft, heard: list[Heard]) -> ScopeItem:
    return ScopeItem(
        id=item_id,
        title=draft.title,
        need=draft.need,
        acceptance=draft.acceptance,
        priority=draft.priority,
        product_questions=draft.product_questions,
        evidence=[
            Evidence(meeting_id=h.meeting_id, turn=h.turn, quote=h.quote, verified=h.verified)
            for h in heard if h.id in draft.covers
        ],
    )


def apply_changes(baseline: Scope, version: int, out: ChangeOut, problems: list[str], heard: list[Heard]) -> Scope:
    """Start from a copy of the approved scope and touch only what the analyst listed."""
    scope = baseline.model_copy(deep=True)
    scope.items = [i.model_copy(update={"change": None}) for i in scope.items if i.active]
    scope.baseline_version = version
    scope.summary = f"{baseline.summary} Latest meeting: {out.summary}"
    scope.questions, scope.issues = list(out.questions), []
    scope.out_of_scope = [x for x in baseline.out_of_scope if x.title not in out.now_included] + out.out_of_scope
    scope.warnings = list(problems)
    last_number = max((int(i.id[1:]) for i in baseline.items), default=0)  # ids are never reused
    by_id = {i.id: i for i in scope.items}

    for c in out.changes:
        if c.kind == "already_covered":
            continue
        if c.kind == "new":
            assert c.item is not None
            last_number += 1
            item = new_item(f"R{last_number}", c.item, heard)
            item.change = Change(kind="new", what_changed=c.what_changed, previous=Hours())
            scope.items.append(item)
            continue
        old = by_id.get(c.baseline_item or "")
        if old is None or old.change is not None:
            scope.warnings.append(f'A change could not be applied ({c.baseline_item}): "{c.what_changed}"')
            continue
        old.change = Change(kind=c.kind, what_changed=c.what_changed, previous=old.hours)
        if c.item is not None and c.kind != "removed":
            fresh = new_item(old.id, c.item, heard)
            old.title, old.need, old.acceptance, old.priority = fresh.title, fresh.need, fresh.acceptance, fresh.priority
            old.product_questions = fresh.product_questions
            old.evidence = [*old.evidence, *fresh.evidence]
        if c.kind == "changed":
            old.solution = "not_checked"  # goes through the product checker and the estimator again
    return scope


def apply_estimates(items: list[ScopeItem], out: EstimatorOut) -> None:
    by_id = {i.id: i for i in items}
    for e in out.estimates:
        if item := by_id.get(e.item_id):
            item.tasks = [Task(**t.model_dump(), id=f"{item.id}.{n}", ai_likely=t.likely) for n, t in enumerate(e.tasks, 1)]


def apply_writing(scope: Scope, written: Written) -> None:
    scope.intro, scope.next_steps = written.out.intro, written.out.next_steps
    texts = {t.item_id: t.client_text for t in written.out.items}
    for item in scope.items:
        item.client_text = texts.get(item.id, item.client_text)
    scope.warnings = [w for w in scope.warnings if not w.startswith("client text")] + written.problems


def hour_warnings(items: list[ScopeItem]) -> list[str]:
    no_hours = [f"{i.id} has no estimate" for i in items if not i.tasks]
    odd = [
        f"{i.id} uses an existing setting but is estimated at {i.hours.likely:g} h"
        for i in items if i.solution == "existing_setting" and i.hours.likely > 6
    ]
    return no_hours + odd
