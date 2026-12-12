"""Data shapes. First what each agent must return, then the scope document we store."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

Text = Annotated[str, Field(min_length=1, max_length=3000)]
Priority = Literal["must", "should", "could"]
Solution = Literal["existing_setting", "setting_plus_custom", "custom", "service", "not_checked"]


# ---------- 1. Reader ----------
class RawRequest(BaseModel):
    title: Text
    detail: Text
    turn: int
    quote: Text
    status: Literal["requested", "idea", "dropped"] = "requested"


class RawFact(BaseModel):
    text: Text
    turn: int


class ReaderOut(BaseModel):
    requests: list[RawRequest] = []
    facts: list[RawFact] = []


class Heard(RawRequest):
    """A request with its own id (Q1, Q2...) so code can check that nothing gets lost later."""

    id: str
    meeting_id: int
    verified: bool  # the quote was found in the transcript


class Notes(BaseModel):
    heard: list[Heard]
    facts: list[str]


# ---------- 2. Consultant / 2b. Change analyst ----------
class ItemDraft(BaseModel):
    title: Text
    need: Text
    acceptance: list[Text] = Field(min_length=1)
    priority: Priority = "should"
    product_questions: list[Text] = Field(min_length=1, max_length=3)
    covers: list[str] = Field(min_length=1)


class Question(BaseModel):
    question: Text
    why: Text
    covers: list[str] = []


class LeftOut(BaseModel):
    title: Text
    reason: Text
    covers: list[str] = []


class ConsultantOut(BaseModel):
    summary: Text
    items: list[ItemDraft] = Field(min_length=1)
    questions: list[Question] = []
    assumptions: list[Text] = []
    out_of_scope: list[LeftOut] = []


ChangeKind = Literal["new", "changed", "clarified", "removed", "already_covered"]


class ChangeDraft(BaseModel):
    kind: ChangeKind
    baseline_item: str | None = None
    what_changed: Text
    item: ItemDraft | None = None
    covers: list[str] = []

    @model_validator(mode="after")
    def _shape(self) -> ChangeDraft:
        if (self.kind == "new") != (self.baseline_item is None):
            raise ValueError("baseline_item must be null for 'new' and set for every other kind")
        if self.kind in ("new", "changed", "clarified") and self.item is None:
            raise ValueError(f"'{self.kind}' needs the full item")
        return self


class ChangeOut(BaseModel):
    summary: Text
    changes: list[ChangeDraft] = []
    questions: list[Question] = []
    out_of_scope: list[LeftOut] = []
    now_included: list[str] = []  # titles that were "not included" before and are part of the scope now


# ---------- 3. Product checker ----------
class Verdict(BaseModel):
    item_id: str
    solution: Literal["existing_setting", "setting_plus_custom", "custom", "service"]
    explanation: Text


class CheckerOut(BaseModel):
    verdicts: list[Verdict]


# ---------- 4. Estimator ----------
class TaskDraft(BaseModel):
    title: Text
    low: float = Field(gt=0, le=200)
    likely: float = Field(gt=0, le=200)
    high: float = Field(gt=0, le=200)
    basis: Text

    @model_validator(mode="after")
    def _order(self) -> TaskDraft:
        if not self.low <= self.likely <= self.high:
            raise ValueError("hours must be low <= likely <= high")
        return self


class ItemEstimate(BaseModel):
    item_id: str
    tasks: list[TaskDraft] = Field(min_length=1)


class EstimatorOut(BaseModel):
    estimates: list[ItemEstimate]


# ---------- 5. Senior reviewer ----------
class Issue(BaseModel):
    item_id: str | None = None
    area: Literal["scope", "estimate"]
    severity: Literal["high", "low"]
    problem: Text
    suggestion: Text


class ReviewerOut(BaseModel):
    issues: list[Issue] = []


# ---------- 6. Proposal writer ----------
class ItemText(BaseModel):
    item_id: str
    client_text: Text


class WriterOut(BaseModel):
    intro: Text
    items: list[ItemText]
    next_steps: Text


# ---------- The scope document ----------
class Evidence(BaseModel):
    meeting_id: int
    turn: int
    quote: str
    verified: bool


class Source(BaseModel):
    title: str
    url: str


class Hours(BaseModel):
    low: float = 0
    likely: float = 0
    high: float = 0

    def __add__(self, other: Hours) -> Hours:
        return Hours(low=self.low + other.low, likely=self.likely + other.likely, high=self.high + other.high)


class Task(TaskDraft):
    id: str
    ai_likely: float  # what the Estimator said, kept when a human changes the hours


class Change(BaseModel):
    kind: Literal["new", "changed", "clarified", "removed"]
    what_changed: str
    previous: Hours


class ScopeItem(BaseModel):
    id: str
    title: str
    need: str
    acceptance: list[str]
    priority: Priority
    product_questions: list[str] = []
    evidence: list[Evidence] = []
    solution: Solution = "not_checked"
    solution_note: str = ""
    sources: list[Source] = []
    tasks: list[Task] = []
    client_text: str = ""
    included: bool = True  # a human can leave an item out of the offer
    change: Change | None = None

    @property
    def active(self) -> bool:
        return self.included and not (self.change and self.change.kind == "removed")

    @property
    def hours(self) -> Hours:
        return sum((Hours(low=t.low, likely=t.likely, high=t.high) for t in self.tasks), Hours())


class Scope(BaseModel):
    summary: str
    items: list[ScopeItem]
    facts: list[str] = []  # budget, dates, who decides. For our side only, never in the proposal
    questions: list[Question] = []
    assumptions: list[str] = []
    out_of_scope: list[LeftOut] = []
    issues: list[Issue] = []  # what the senior reviewer still worries about
    warnings: list[str] = []  # what plain code found
    intro: str = ""
    next_steps: str = ""
    hourly_rate: float | None = None  # set by a human; never invented by a model
    currency: str = "USD"
    meeting_ids: list[int] = []
    baseline_version: int | None = None
    prompt_version: str = ""

    def item(self, item_id: str) -> ScopeItem:
        return next(i for i in self.items if i.id == item_id)

    @property
    def total(self) -> Hours:
        return sum((i.hours for i in self.items if i.active), Hours())

    @property
    def extra(self) -> Hours:
        """Work outside the agreed scope: all of a new item, and the growth of a changed one.

        Savings (removed or smaller items) are shown separately and never hide extra work."""
        out = Hours()
        for i in self.items:
            if not i.active or not i.change:
                continue
            if i.change.kind == "new":
                out += i.hours
            elif i.change.kind == "changed":
                h, p = i.hours, i.change.previous
                out += Hours(low=max(0, h.low - p.low), likely=max(0, h.likely - p.likely), high=max(0, h.high - p.high))
        return out

    @property
    def saved_likely(self) -> float:
        out = 0.0
        for i in self.items:
            if i.change and i.change.kind != "new":
                out += max(0, i.change.previous.likely - (i.hours.likely if i.active else 0))
        return out
