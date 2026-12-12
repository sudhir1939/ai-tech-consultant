"""What a human can do with a draft: change hours and words, leave items out, approve or reject."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .agents import client_text_problems
from .models import Hours, Scope
from .store import NotAllowed, Store


class TaskEdit(BaseModel):
    low: float = Field(gt=0, le=500)
    likely: float = Field(gt=0, le=500)
    high: float = Field(gt=0, le=500)


class ItemEdit(BaseModel):
    included: bool = True
    client_text: str = Field(min_length=1, max_length=3000)
    reason: str = Field(default="", max_length=300)  # why the hours were changed


class DraftEdit(BaseModel):
    intro: str = Field(min_length=1, max_length=3000)
    next_steps: str = Field(min_length=1, max_length=3000)
    hourly_rate: float | None = Field(default=None, gt=0, le=10_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    items: dict[str, ItemEdit] = {}
    tasks: dict[str, TaskEdit] = {}


def save_edit(store: Store, project_id: int, version: int, edit: DraftEdit, editor: str) -> Scope:
    """Apply a human's changes. Changed hours become a lesson for the Estimator (after approval)."""
    row, scope = store.version(project_id, version)
    if row["status"] != "draft":
        raise NotAllowed("Only a draft can be edited.")
    for task_id, t in edit.tasks.items():
        if not t.low <= t.likely <= t.high:
            raise NotAllowed(f"Task {task_id}: the hours must go up from low to likely to high.")

    changed: list[str] = []
    corrections: list[tuple[str, str, str, float, float, str]] = []
    for item in scope.items:
        item_edit = edit.items.get(item.id)
        if item_edit:
            if item_edit.included != item.included:
                changed.append(f"{item.id} {'included' if item_edit.included else 'left out'}")
            item.included, item.client_text = item_edit.included, item_edit.client_text.strip()
        for task in item.tasks:
            hours = edit.tasks.get(task.id)
            if hours is None or (hours.low, hours.likely, hours.high) == (task.low, task.likely, task.high):
                continue
            changed.append(f"{task.id} {task.likely:g} -> {hours.likely:g} h")
            task.low, task.likely, task.high = hours.low, hours.likely, hours.high
            reason = item_edit.reason.strip() if item_edit else ""
            corrections.append((task.id, task.title, item.solution, task.ai_likely, hours.likely, reason))
    scope.intro, scope.next_steps = edit.intro.strip(), edit.next_steps.strip()
    if (edit.hourly_rate, edit.currency) != (scope.hourly_rate, scope.currency):
        changed.append(f"rate {edit.hourly_rate or 'none'} {edit.currency}")
    scope.hourly_rate, scope.currency = edit.hourly_rate, edit.currency
    scope.warnings = [w for w in scope.warnings if not w.startswith("client text")] + client_text_problems(
        [scope.intro, scope.next_steps, *(i.client_text for i in scope.items if i.active)]
    )
    store.save_draft(project_id, version, scope, editor, ", ".join(changed) or "text")
    for task_id, title, solution, ai, human, reason in corrections:
        store.set_lesson(project_id, version, task_id, title, solution, ai, human, reason, editor)
    return scope


def approve(store: Store, project_id: int, version: int, approver: str, read_warnings: bool) -> str:
    """The only way anything reaches the client. Returns the secret part of the client link."""
    _, scope = store.version(project_id, version)
    if not approver.strip():
        raise NotAllowed("Write your name: an approval needs a person.")
    active = [i for i in scope.items if i.active]
    if not active and not any(i.change for i in scope.items):
        raise NotAllowed("There is nothing in this scope.")
    unfinished = [i.id for i in active if not i.tasks or i.solution == "not_checked" or not i.client_text]
    if unfinished:
        raise NotAllowed(f"Not complete: {', '.join(unfinished)}. Leave these items out or run the team again.")
    if (scope.warnings or scope.issues) and not read_warnings:
        raise NotAllowed("There are open warnings. Read them and tick the box before you approve.")
    token = store.decide(project_id, version, True, approver.strip())
    assert token is not None
    return token


def reject(store: Store, project_id: int, version: int, reviewer: str, reason: str) -> None:
    if not reason.strip():
        raise NotAllowed("Write why you reject it.")
    store.decide(project_id, version, False, reviewer.strip() or "reviewer", reason.strip())


def price(hours: float, scope: Scope) -> str | None:
    return f"{scope.currency} {hours * scope.hourly_rate:,.0f}" if scope.hourly_rate else None


def correction_history(store: Store) -> list[dict[str, object]]:
    """Is the Estimator getting better? For each approved version: how far people moved its hours.

    0% = the hours were approved as they were. Falling numbers mean the lessons help."""
    out: list[dict[str, object]] = []
    for row in store.rows(
        "SELECT v.project_id, v.version, v.doc, v.decided_at, p.name FROM versions v JOIN projects p ON p.id=v.project_id "
        "WHERE v.status='approved' ORDER BY v.decided_at, v.project_id, v.version"
    ):
        scope = Scope.model_validate_json(row["doc"])
        # Only tasks estimated for this version; copied ones were judged before.
        fresh = [
            t for i in scope.items if i.active and (scope.baseline_version is None or (i.change and i.change.kind in ("new", "changed")))
            for t in i.tasks
        ]
        if fresh:
            moved = sum(abs(t.likely - t.ai_likely) for t in fresh) / sum(t.ai_likely for t in fresh)
            out.append({
                "project": row["name"], "version": row["version"], "date": row["decided_at"][:10], "tasks": len(fresh),
                "edited": sum(t.likely != t.ai_likely for t in fresh), "moved_pct": round(100 * moved, 1),
            })
    return out


def group_changes(scope: Scope) -> dict[str, list[dict[str, object]]]:
    """The follow-up view: what changed, what is new, what is gone, what stays."""
    groups: dict[str, list[dict[str, object]]] = {k: [] for k in ("new", "changed", "clarified", "removed", "same")}
    for i in scope.items:
        if not i.included:
            continue
        now_hours = i.hours if i.active else Hours()
        before = i.change.previous if i.change else i.hours
        groups[i.change.kind if i.change else "same"].append({
            "id": i.id, "title": i.title, "text": i.change.what_changed if i.change else "",
            "before": before.likely, "after": now_hours.likely, "difference": now_hours.likely - before.likely,
        })
    return groups
