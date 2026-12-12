"""Task 3 eval: 34 labeled cases, one stage of the team at a time, graded by plain code.

  python -m scoper.evaluation --split dev                          while developing
  python -m scoper.evaluation --split holdout                      once, at the end
  python -m scoper.evaluation --split all --stages followups --model gemini:gemini-3.5-flash
  python -m scoper.evaluation --resume evaluation/results/<file>   grade only what is missing

Stages (each uses the real prompts and the real checks of agents.py):
  meetings   transcript -> Reader -> Consultant: is every request there, nothing dropped or invented?
  followups  transcript + approved scope -> Reader -> Change analyst: right change on the right item?
  product    fixed items -> Task 1 API -> Product checker: setting, custom code or service?
  estimates  the same 5 items estimated three times in a different order: how stable are the hours?

A network or quota problem is an ERROR and is not counted as a wrong answer.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .agents import PROMPT_VERSION, Team
from .app import build_team
from .config import TASK_DIR, settings
from .knowledge import KBAnswer, KnowledgeUnavailable
from .llm import BadModelOutput, ModelUnavailable, Usage
from .models import ChangeOut, ConsultantOut, Evidence, Notes, Question, Scope, ScopeItem, Verdict
from .transcript import parse_transcript

EVAL_DIR = TASK_DIR / "evaluation"
STAGES = ("meetings", "followups", "product", "estimates")
Case = dict[str, Any]

SMALL_TALK = [
    "Karin: The train was late again this morning, I stood there for twenty minutes in the rain.",
    "Sam: Oh no. We had the same last week, I ended up working from the station cafe.",
    "Karin: My colleague brought a cake today, so it is a good day after all.",
    "Sam: What kind of cake? We only ever get biscuits here, and not the good ones.",
    "Karin: Apple, with cinnamon. Her grandmother's recipe, she will not tell us what is in it.",
    "Sam: Families and their recipes. My father guards his soup like a state secret.",
    "Karin: The summer party was lovely, by the way, we had two hundred people and no rain at all.",
    "Sam: That sounds great. I saw the pictures in the newsletter, everybody looked happy.",
]


def transcript_of(case: Case) -> str:
    """The long case puts each request far away from the next one, between small talk."""
    lines: list[str] = case["transcript"]
    if not case.get("filler_words"):
        return "\n".join(lines)
    per_gap = case["filler_words"] // len(lines)
    out: list[str] = []
    n = 0
    for line in lines[:-1]:
        out.append(line)
        words = 0
        while words < per_gap * len(lines) / (len(lines) - 1):
            talk = SMALL_TALK[n % len(SMALL_TALK)]
            out.append(talk)
            words += len(talk.split())
            n += 1
    return "\n".join([*out, lines[-1]])


def has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE | re.DOTALL) is not None


# ---------- Grading: every function returns the list of things that are wrong ----------
def grade_meeting(case: Case, notes: Notes, out: ConsultantOut, uncovered: list[str]) -> list[str]:
    items = [f"{i.title}. {i.need} {' '.join(i.acceptance)}" for i in out.items]
    titles = [f"{i.title}. {i.need}" for i in out.items]
    wrong = [f"missing: {p}" for p in case["asks"] if not any(has(p, t) for t in items)]
    wrong += [f"dropped by the client but in scope: {p}" for p in case.get("dropped", []) if any(has(p, t) for t in titles)]
    wrong += [f"invented item: {p}" for p in case.get("not_items", []) if any(has(p, i.title) for i in out.items)]
    wrong += [f"only an idea, but 'must': {p}" for p in case.get("not_must", []) if any(has(p, t) and i.priority == "must" for i, t in zip(out.items, titles, strict=True))]
    wrong += [f"question not asked: {p}" for p in case.get("questions", []) if not any(has(p, q.question) for q in out.questions)]
    if len(out.items) > case["max_items"]:
        wrong.append(f"{len(out.items)} items, at most {case['max_items']} expected")
    wrong += [f"invented quote: {h.quote}" for h in notes.heard if not h.verified]
    return wrong + uncovered


def grade_followup(case: Case, out: ChangeOut, problems: list[str]) -> list[str]:
    real = [c for c in out.changes if c.kind != "already_covered"]
    wrong: list[str] = []
    for want in case["changes"]:
        allowed = {None if x == "null" else x for x in want["item"].split("|")} if want["item"] else {None}
        match = [
            c for c in real
            if c.kind in want["kinds"] and c.baseline_item in allowed
            and has(want["about"], f"{c.what_changed} {c.item.title if c.item else ''} {' '.join(c.item.acceptance) if c.item else ''}")
        ]
        if not match:
            wrong.append(f"missing: {'/'.join(want['kinds'])} {want['item'] or 'new item'} {want['about']}".strip())
    wrong += [f"touched {c.baseline_item} ({c.kind}) without a reason" for c in real if c.baseline_item in case["untouched"] and c.kind != "clarified"]
    new = [c for c in real if c.kind == "new"]
    if len(new) > case["max_new"]:
        wrong.append(f"{len(new)} new items, at most {case['max_new']} expected")
    wrong += [f"taken back by the client but new: {p}" for p in case.get("not_new", []) if any(c.item and has(p, c.item.title) for c in new)]
    wrong += [f"still listed as not included: {t}" for t in case.get("now_included", []) if t not in out.now_included]
    asked = " | ".join(q.question for q in out.questions)
    wrong += [f"open question was lost: {p}" for p in case.get("questions", []) if not has(p, asked)]
    wrong += [f"asked again although answered: {p}" for p in case.get("no_questions", []) if has(p, asked)]
    return wrong + problems


def grade_product(case: Case, verdict: Verdict | None, answers: list[KBAnswer]) -> list[str]:
    if verdict is None:
        return ["no verdict"]
    wrong = []
    if verdict.solution not in case["solutions"]:
        wrong.append(f"{verdict.solution} instead of {' or '.join(case['solutions'])}")
    found = {s.article_id for a in answers for s in a.sources}
    if case["articles"] and not found & set(case["articles"]):
        wrong.append("Task 1 did not return the right article")
    return wrong


# ---------- Running ----------
def baseline_scope(data: Case) -> Scope:
    items = [ScopeItem(**i, evidence=[Evidence(meeting_id=1, turn=1, quote="", verified=True)]) for i in data["items"]]
    return Scope(summary=data["summary"], items=items, questions=[Question(**q) for q in data["questions"]], out_of_scope=data["out_of_scope"])


async def run_meeting(team: Team, case: Case, usage: Usage) -> tuple[list[str], Any]:
    notes = await team.read([(1, parse_transcript(transcript_of(case)))], usage)
    out, problems = await team.consult(notes, usage)
    return grade_meeting(case, notes, out, problems), {"notes": notes.model_dump(), "out": out.model_dump()}


async def run_followup(team: Team, case: Case, baseline: Scope, usage: Usage) -> tuple[list[str], Any]:
    notes = await team.read([(2, parse_transcript(transcript_of(case)))], usage)
    out, problems = await team.compare(notes, baseline, usage)
    return grade_followup(case, out, problems), {"notes": notes.model_dump(), "out": out.model_dump()}


def product_item(case: Case) -> ScopeItem:
    return ScopeItem(
        id=f"R{int(case['id'][1:])}", title=case["title"], need=case["need"], acceptance=case["acceptance"],
        priority="should", product_questions=case["questions"],
    )


async def run_estimates(team: Team, product_cases: list[Case], usage: Usage) -> dict[str, Any]:
    """No right answer exists for hours, so this measures how much they move, not whether they are true."""
    chosen = [c for c in product_cases if c["id"] in ("P01", "P04", "P07", "P08", "P09")]
    items = [product_item(c).model_copy(update={"solution": c["solutions"][0]}) for c in chosen]
    runs: dict[str, list[float]] = {i.title: [] for i in items}
    for shift in range(3):
        order = items[shift:] + items[:shift]
        out, _ = await team.estimate(order, usage)
        hours = {e.item_id: sum(t.likely for t in e.tasks) for e in out.estimates}
        for i in items:
            runs[i.title].append(hours.get(i.id, 0))
    totals = [sum(v[n] for v in runs.values()) for n in range(3)]
    return {
        "hours": runs, "totals": totals,
        "total_spread_pct": round(100 * (max(totals) - min(totals)) / (sum(totals) / 3), 1),
        "item_spread_pct": {k: round(100 * (max(v) - min(v)) / (sum(v) / 3), 1) for k, v in runs.items()},
    }


def summarise(results: dict[str, Case]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for stage in ("meetings", "followups", "product"):
        graded = [r for r in results.values() if r["stage"] == stage and not r["error"]]
        if graded:
            passed = sum(not r["wrong"] for r in graded)
            out[stage] = {
                "cases": len(graded), "passed": passed, "pass_pct": round(100 * passed / len(graded), 1),
                "avg_calls": round(sum(r["calls"] for r in graded) / len(graded), 1),
                "avg_tokens_in": round(sum(r["tokens_in"] for r in graded) / len(graded)),
                "avg_tokens_out": round(sum(r["tokens_out"] for r in graded) / len(graded)),
                "median_seconds": sorted(r["seconds"] for r in graded)[len(graded) // 2],
            }
    out["not_graded"] = [k for k, r in results.items() if r["error"]]
    out["failed"] = {k: r["wrong"] for k, r in results.items() if r["wrong"]}
    return out


async def evaluate(split: str, stages: list[str], model: str, only: set[str], path: Path, results: dict[str, Case]) -> dict[str, Any]:
    cases = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf8"))
    provider, _, name = model.partition(":")
    cfg = replace(settings, llm_provider=provider, gemini_model=name if provider == "gemini" else settings.gemini_model,
                  anthropic_model=name if provider == "anthropic" else settings.anthropic_model)
    team = build_team(cfg)
    baseline = baseline_scope(cases["baseline"])
    report: dict[str, Any] = {"model": model, "split": split, "stages": stages, "prompts": PROMPT_VERSION}

    def wanted(stage: str) -> list[Case]:
        return [
            c for c in cases[stage]
            if stage in stages and split in (c["split"], "all") and (not only or c["id"] in only)
            and (c["id"] not in results or results[c["id"]]["error"])
        ]

    def save() -> None:
        report.update(summary=summarise(results), results=results)
        path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf8")

    async def one(stage: str, case: Case, work: Callable[[Usage], Awaitable[tuple[list[str], Any]]]) -> bool:
        usage, start, wrong, output, error = Usage(), time.perf_counter(), [], None, None
        try:
            wrong, output = await work(usage)
        except BadModelOutput as exc:
            wrong = [f"wrong format twice: {exc}"]  # the model's fault, so it counts
        except (ModelUnavailable, KnowledgeUnavailable) as exc:
            error = str(exc)
        results[case["id"]] = {
            "stage": stage, "tests": case.get("tests", case.get("title")), "wrong": wrong, "error": error, "calls": usage.calls,
            "tokens_in": usage.input_tokens, "tokens_out": usage.output_tokens, "seconds": round(time.perf_counter() - start, 1), "output": output,
        }
        print(f"  {case['id']} {'ERROR ' + error[:90] if error else 'FAIL ' + '; '.join(wrong) if wrong else 'pass'}", flush=True)
        save()
        return error is None

    async def run_all() -> None:
        for c in wanted("meetings"):
            if not await one("meetings", c, lambda u, c=c: run_meeting(team, c, u)):  # type: ignore[misc]
                return
        for c in wanted("followups"):
            if not await one("followups", c, lambda u, c=c: run_followup(team, c, baseline, u)):  # type: ignore[misc]
                return
        if batch := wanted("product"):
            usage, start = Usage(), time.perf_counter()
            try:  # one call for all items, as in a real run
                verdicts, answers, _ = await team.check_product([product_item(c) for c in batch], usage)
            except (ModelUnavailable, KnowledgeUnavailable) as exc:
                print(f"  product ERROR {str(exc)[:90]}")
                report["product_error"] = str(exc)
                return
            by_id = {v.item_id: v for v in verdicts}
            for c in batch:
                key = product_item(c).id
                verdict = by_id.get(key)
                wrong = grade_product(c, verdict, answers[key])
                results[c["id"]] = {
                    "stage": "product", "tests": c["title"], "wrong": wrong, "error": None, "calls": round(usage.calls / len(batch), 2),
                    "tokens_in": usage.input_tokens // len(batch), "tokens_out": usage.output_tokens // len(batch),
                    "seconds": round((time.perf_counter() - start) / len(batch), 1),
                    "output": {"verdict": verdict.model_dump() if verdict else None, "kb": [a.model_dump() for a in answers[key]]},
                }
                print(f"  {c['id']} {'FAIL ' + '; '.join(wrong) if wrong else 'pass'}", flush=True)
            save()  # before the next stage: a stopped run must not grade these cases a second time
        if "estimates" in stages and "estimates" not in report:
            try:
                report["estimates"] = await run_estimates(team, cases["product"], Usage())
            except ModelUnavailable as exc:
                print(f"  estimates ERROR {str(exc)[:90]}")

    if path.exists():
        report.update({k: v for k, v in json.loads(path.read_text(encoding="utf8")).items() if k == "estimates"})
    await run_all()
    save()
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    parser.add_argument("--stages", default=",".join(STAGES))
    parser.add_argument("--model", default=":".join(settings.model_for("reader")))
    parser.add_argument("--only", default="")
    parser.add_argument("--resume", type=Path)
    a = parser.parse_args()
    split, stages, model, results = a.split, a.stages.split(","), a.model, {}
    path = a.resume
    if path:
        old = json.loads(path.read_text(encoding="utf8"))
        if old["prompts"] != PROMPT_VERSION:
            raise SystemExit("This file was made with other prompts; mixing them would be misleading.")
        split, stages, model, results = old["split"], old["stages"], old["model"], old["results"]
    else:
        (EVAL_DIR / "results").mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-z0-9.-]+", "_", model.partition(":")[2], flags=re.I)
        path = EVAL_DIR / "results" / f"{split}_{safe}_{datetime.now():%Y-%m-%dT%H-%M-%S}.json"
    print(f"{model}, {split}, {stages}\n{path}")
    report = asyncio.run(evaluate(split, stages, model, set(filter(None, a.only.split(","))), path, results))
    print(json.dumps({**report["summary"], "estimates": report.get("estimates")}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
