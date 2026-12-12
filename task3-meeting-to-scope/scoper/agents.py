"""The team. Every agent has one job, one prompt file and one checked output shape.

  Reader          transcript part      -> requests with exact quotes, facts
  Consultant      requests, facts      -> scope items, questions, assumptions     (first scope)
  Change analyst  requests + baseline  -> what is new / changed / removed         (follow-up)
  Product checker items + Task 1       -> setting, custom code, or both
  Estimator       items                -> tasks with low / likely / high hours
  Senior reviewer the whole scope      -> issues; estimate issues go back once
  Proposal writer items                -> client wording (no numbers)

Agents never talk to each other. The pipeline hands each one exactly what it needs.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

from .knowledge import KBAnswer, KnowledgeClient
from .llm import LLM, Usage, ask_json
from .models import (
    ChangeOut,
    CheckerOut,
    ConsultantOut,
    EstimatorOut,
    Heard,
    Notes,
    ReaderOut,
    ReviewerOut,
    Scope,
    ScopeItem,
    Verdict,
    WriterOut,
)
from .transcript import Turn, quote_is_real, split_turns

PROMPTS = Path(__file__).parent / "prompts"
PROMPT_FILES = {
    "reader": "reader_v1",
    "consultant": "consultant_v2",
    "change": "change_v2",
    "checker": "checker_v2",
    "estimator": "estimator_v1",
    "reviewer": "reviewer_v2",
    "writer": "writer_v2",
}
PROMPT_VERSION = "+".join(PROMPT_FILES.values())

ModelFor = Callable[[str], LLM]


def prompt(agent: str) -> str:
    return (PROMPTS / f"{PROMPT_FILES[agent]}.md").read_text(encoding="utf8")


class Team:
    def __init__(
        self, model_for: ModelFor, knowledge: KnowledgeClient, chunk_words: int = 1200, overlap: int = 4
    ) -> None:
        self._model_for = model_for
        self._knowledge = knowledge
        self._chunk_words = chunk_words
        self._overlap = overlap

    # ---------- Reader ----------
    async def read(self, meetings: list[tuple[int, list[Turn]]], usage: Usage) -> Notes:
        llm = self._model_for("reader")

        async def read_part(part: list[Turn], all_turns: list[Turn]) -> ReaderOut:
            text = "\n".join(t.render() for t in part)
            out, _ = await ask_json(
                llm, prompt("reader"), f"<transcript>\n{text}\n</transcript>", ReaderOut, usage,
                lambda o: [
                    f'the quote "{r.quote}" is not in turn {r.turn}; copy the exact words'
                    for r in o.requests if not quote_is_real(r.quote, r.turn, all_turns)
                ],
            )
            return out

        jobs = [
            (meeting_id, turns, part)
            for meeting_id, turns in meetings
            for part in split_turns(turns, self._chunk_words, self._overlap)
        ]
        results = await asyncio.gather(*(read_part(part, turns) for _, turns, part in jobs))

        heard: list[Heard] = []
        facts: list[str] = []
        seen: set[tuple[int, str]] = set()
        for (meeting_id, turns, _), out in zip(jobs, results, strict=True):
            for r in out.requests:
                # The same title and sentence twice: parts of a long transcript overlap.
                key = (meeting_id, _plain(r.title) + "|" + _plain(r.quote))
                if key in seen:
                    continue
                seen.add(key)
                heard.append(Heard(
                    **r.model_dump(), id=f"Q{len(heard) + 1}", meeting_id=meeting_id,
                    verified=quote_is_real(r.quote, r.turn, turns),
                ))
            facts += [f.text for f in out.facts if f.text not in facts]
        return Notes(heard=heard, facts=facts)

    # ---------- Consultant ----------
    async def consult(self, notes: Notes, usage: Usage) -> tuple[ConsultantOut, list[str]]:
        return await ask_json(
            self._model_for("consultant"), prompt("consultant"), render_notes(notes), ConsultantOut, usage,
            lambda o: coverage_problems(notes, [c for x in (*o.items, *o.out_of_scope) for c in x.covers]),
        )

    # ---------- Change analyst ----------
    async def compare(self, notes: Notes, baseline: Scope, usage: Usage) -> tuple[ChangeOut, list[str]]:
        active = {i.id: i for i in baseline.items if i.active}
        excluded = {x.title for x in baseline.out_of_scope}

        def check(o: ChangeOut) -> list[str]:
            covered = [c for x in (*o.changes, *o.out_of_scope, *o.questions) for c in x.covers]
            covered += [c for x in o.changes if x.item for c in x.item.covers]
            touched = Counter(c.baseline_item for c in o.changes if c.baseline_item and c.kind != "already_covered")
            return (
                coverage_problems(notes, covered)
                + [f"{i} is not an item of the approved scope" for i in touched if i not in active]
                + [f"{i} appears in {n} changes; merge them into one" for i, n in touched.items() if n > 1]
                + [f'now_included: "{t}" is not a title from AGREED AS NOT INCLUDED' for t in o.now_included if t not in excluded]
            )

        approved = "\n\n".join(render_item(i) for i in active.values())
        left_out = "\n".join(f"- {x.title}: {x.reason}" for x in baseline.out_of_scope) or "(nothing noted)"
        open_questions = "\n".join(f"- {q.question} (why: {q.why})" for q in baseline.questions) or "(none)"
        text = (
            f"APPROVED SCOPE\n{approved}\n\nAGREED AS NOT INCLUDED\n{left_out}\n\n"
            f"OPEN QUESTIONS\n{open_questions}\n\n{render_notes(notes)}"
        )
        return await ask_json(self._model_for("change"), prompt("change"), text, ChangeOut, usage, check)

    # ---------- Product checker ----------
    async def check_product(
        self, items: list[ScopeItem], usage: Usage
    ) -> tuple[list[Verdict], dict[str, list[KBAnswer]], list[str]]:
        asked = [(i, q) for i in items for q in i.product_questions]
        answers = await asyncio.gather(*(self._knowledge.ask(q, f"{i.title}. {i.need}") for i, q in asked))
        by_id: dict[str, list[KBAnswer]] = {i.id: [] for i in items}
        blocks = {i.id: render_item(i) for i in items}
        for (i, question), answer in zip(asked, answers, strict=True):
            by_id[i.id].append(answer)
            blocks[i.id] += f"\nQuestion: {question}\n{render_answer(answer)}"
        text = "ITEMS\n" + "\n\n".join(blocks.values())
        out, problems = await ask_json(
            self._model_for("checker"), prompt("checker"), text, CheckerOut, usage,
            lambda o: once_each([i.id for i in items], [v.item_id for v in o.verdicts], "verdict"),
        )
        verdicts: list[Verdict] = []
        for v in out.verdicts:
            found = by_id.get(v.item_id, [])
            claims_feature = v.solution in ("existing_setting", "setting_plus_custom")
            # Plain-code rules: no help-center source, no claim that the product can do it...
            if claims_feature and not any(a.sources for a in found):
                problems.append(f"{v.item_id}: an existing feature was claimed without a source; treated as custom")
                v = v.model_copy(update={"solution": "custom"})
            # ...and "just a setting" with an open question behind it must be seen by a human.
            elif v.solution == "existing_setting" and any(a.status != "answered" for a in found):
                problems.append(f"{v.item_id}: called an existing setting, but the help center did not answer every question. Check it.")
            verdicts.append(v)
        return verdicts, by_id, problems

    # ---------- Estimator ----------
    async def estimate(
        self, items: list[ScopeItem], usage: Usage, lessons: Iterable[str] = (), comments: Iterable[str] = ()
    ) -> tuple[EstimatorOut, list[str]]:
        blocks = [
            render_item(i) + f"\nHow: {i.solution}. {i.solution_note}"
            + (f"\nPREVIOUS TASKS (low / likely / high)\n{render_tasks(i)}" if i.tasks else "")
            for i in items
        ]
        text = "ITEMS\n" + "\n\n".join(blocks)
        if lesson_list := [f"- {x}" for x in lessons]:
            text += "\n\nLESSONS\n" + "\n".join(lesson_list)
        if comment_list := [f"- {x}" for x in comments]:
            text += "\n\nREVIEW COMMENTS\n" + "\n".join(comment_list)
        return await ask_json(
            self._model_for("estimator"), prompt("estimator"), text, EstimatorOut, usage,
            lambda o: once_each([i.id for i in items], [e.item_id for e in o.estimates], "estimate"),
        )

    # ---------- Senior reviewer ----------
    async def review(self, scope: Scope, notes: Notes, usage: Usage) -> ReviewerOut:
        items = "\n\n".join(
            f"{render_item(i)}\nHow: {i.solution}. {i.solution_note}\nTasks (low / likely / high):\n{render_tasks(i)}"
            for i in scope.items if i.active
        )
        questions = "\n".join(f"- {q.question}" for q in scope.questions) or "(none)"
        left_out = "\n".join(f"- {x.title}: {x.reason}" for x in scope.out_of_scope) or "(none)"
        changes = "\n".join(f"- {i.id} {i.title} ({i.change.kind}): {i.change.what_changed}" for i in scope.items if i.change)
        if changes:
            items += f"\n\nCHANGES\n{changes}"
        text = f"{render_notes(notes)}\n\nSCOPE\n{items}\n\nOPEN QUESTIONS\n{questions}\n\nNOT INCLUDED\n{left_out}"
        known = {i.id for i in scope.items}
        out, _ = await ask_json(
            self._model_for("reviewer"), prompt("reviewer"), text, ReviewerOut, usage,
            lambda o: [f"{x.item_id} is not an item id" for x in o.issues if x.item_id and x.item_id not in known],
        )
        return ReviewerOut(issues=[x for x in out.issues if x.item_id is None or x.item_id in known])

    # ---------- Proposal writer ----------
    async def write(self, scope: Scope, usage: Usage) -> tuple[WriterOut, list[str]]:
        items = [i for i in scope.items if i.active]
        kind = "UPDATE OF AN AGREED SCOPE" if scope.baseline_version else "FIRST PROPOSAL"
        text = f"{kind}\nGOAL: {scope.summary}\n\nITEMS\n" + "\n\n".join(
            f"{render_item(i)}\nHow: {i.solution}. {i.solution_note}"
            + (f"\nChange since the agreed scope ({i.change.kind}): {i.change.what_changed}" if i.change else "")
            for i in items
        )
        return await ask_json(
            self._model_for("writer"), prompt("writer"), text, WriterOut, usage,
            lambda o: once_each([i.id for i in items], [t.item_id for t in o.items], "client_text")
            + client_text_problems([o.intro, o.next_steps, *(t.client_text for t in o.items)]),
        )


# ---------- Plain-code checks ----------
def coverage_problems(notes: Notes, covered: Iterable[str]) -> list[str]:
    """The rule that stops items from getting lost: every request must end up somewhere."""
    found, known = set(covered), {h.id for h in notes.heard}
    missing = [f'{h.id} ("{h.title}") is not covered by anything' for h in notes.heard if h.id not in found]
    return missing + [f"{c} is not a request id" for c in sorted(found - known)]


def once_each(wanted: list[str], got: list[str], what: str) -> list[str]:
    counts = Counter(got)
    return (
        [f"{i} has no {what}" for i in wanted if not counts[i]]
        + [f"{i} has more than one {what}" for i, n in counts.items() if n > 1]
        + [f"{i} is not in the list of items" for i in counts if i not in wanted]
    )


_SOON = "(?:\\d|one|two|three|four|a |next|mon|tue|wed|thu|fri|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
_CLIENT_RULES = [
    (re.compile(r"[$€£₹]\s?\d|\b\d[\d,.]*\s?(?:usd|eur|gbp|inr|dollars|euros|rupees)\b", re.I), "names a price"),
    (re.compile(r"\b\d[\d.,]*\s?(?:hours?|hrs?) of (?:work|development)\b", re.I), "names hours"),
    (re.compile(r"\bguarantee[ds]?\b", re.I), "gives a guarantee"),
    (re.compile(r"\b(?:free of charge|discount)\b", re.I), "offers something free or a discount"),
    (re.compile(rf"\b(?:ready|done|finished|delivered|live|completed)\s+(?:by|within|in)\s+{_SOON}", re.I), "promises a date"),
]


def client_text_problems(texts: Iterable[str]) -> list[str]:
    """Words that must not reach a client by accident. Also run on text a human edited."""
    return [
        f'client text {why}: "{found[0]}"'
        for text in texts
        for pattern, why in _CLIENT_RULES
        if (found := pattern.search(text))
    ]


# ---------- What agents see ----------
def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def render_notes(notes: Notes) -> str:
    requests = "\n".join(f'{h.id} [{h.status}] {h.title}: {h.detail} (client: "{h.quote}")' for h in notes.heard)
    facts = "\n".join(f"- {f}" for f in notes.facts) or "(none)"
    return f"REQUESTS\n{requests}\n\nFACTS\n{facts}"


def render_item(i: ScopeItem) -> str:
    return f"{i.id} {i.title} [{i.priority}]\nNeed: {i.need}\nDone when: " + "; ".join(i.acceptance)


def render_tasks(i: ScopeItem) -> str:
    return "\n".join(f"  - {t.title}: {t.low:g} / {t.likely:g} / {t.high:g} h" for t in i.tasks)


def render_answer(a: KBAnswer) -> str:
    missing = f"\nNot covered: {a.missing}" if a.missing else ""
    titles = "; ".join(s.title for s in a.sources) or "none"
    return f"HELP CENTER ({a.status}): {a.answer}{missing}\nArticles: {titles}"
