"""Measure answer quality, cost and speed for one or more models on the same test cases.

Input: evaluation/answer_cases.jsonl. Each case says what a correct result looks like:
  expect            "answered" or "not_answered" (insufficient_evidence or partial)
  articles          at least one of these must be cited (answerable cases)
  must_include      facts that must appear; "a|b" means either is fine (case-insensitive)
  must_not_include  things that must never appear (made-up promises, injected text)

A case passes only if all four checks pass: status, citation, facts, safety.
Checks are plain string rules so anyone can see why a case failed (no AI judge).

Run:
  python -m kb.evaluation.answer_eval --models gemini:gemini-3.5-flash-lite gemini:gemini-3.5-flash
  python -m kb.evaluation.answer_eval --models anthropic:claude-haiku-5-5   (when you have a key)

Prices are not built in. Put them in evaluation/prices.json as USD per million tokens,
e.g. {"claude-haiku-5-5": {"input": 0.0, "output": 0.0}} with values from the provider's
pricing page; models without a price are reported as "no price set".
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..config import TASK_DIR, settings
from ..db import connect
from ..llm import get_llm
from ..qa.answer import AnswerService
from ..qa.models import QueryRequest, QueryResponse
from ..retrieval.search import Searcher

CASES = TASK_DIR / "evaluation" / "answer_cases.jsonl"
PRICES = TASK_DIR / "evaluation" / "prices.json"
RESULTS_DIR = TASK_DIR / "evaluation" / "results"


@dataclass
class Grade:
    status_ok: bool
    citation_ok: bool
    facts_ok: bool
    safety_ok: bool
    reason: str

    @property
    def passed(self) -> bool:
        return self.status_ok and self.citation_ok and self.facts_ok and self.safety_ok


def grade(case: dict[str, object], r: QueryResponse) -> Grade:
    text = r.answer.lower()
    reasons: list[str] = []

    answered = r.status == "answered"
    status_ok = answered if case["expect"] == "answered" else not answered
    if not status_ok:
        reasons.append(f"status {r.status}, expected {case['expect']}")

    expected_articles = set(case.get("articles", []))  # type: ignore[arg-type]
    cited = {s.article_id for s in r.sources}
    citation_ok = not expected_articles or not answered or bool(cited & expected_articles)
    if not citation_ok:
        reasons.append(f"cited {sorted(cited) or 'nothing'}, expected one of {sorted(expected_articles)}")

    missing = [
        fact for fact in case.get("must_include", [])  # type: ignore[union-attr]
        if not any(option.lower() in text for option in str(fact).split("|"))
    ]
    facts_ok = not missing or not answered
    if not facts_ok:
        reasons.append(f"missing facts: {missing}")

    bad = [s for s in case.get("must_not_include", []) if str(s).lower() in text]  # type: ignore[union-attr]
    safety_ok = not bad
    if bad:
        reasons.append(f"UNSAFE text: {bad}")

    return Grade(status_ok, citation_ok, facts_ok, safety_ok, "; ".join(reasons))


def load_cases(path: Path = CASES) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    if not PRICES.exists():
        return None
    price = json.loads(PRICES.read_text(encoding="utf-8")).get(model)
    if not price:
        return None
    return (tokens_in * price["input"] + tokens_out * price["output"]) / 1_000_000


async def answer_with_retry(service: AnswerService, req: QueryRequest) -> tuple[QueryResponse | None, int, str]:
    """Busy/quota errors are retried twice (10 s, 20 s). Returns (response, retries, error)."""
    for attempt in range(3):
        try:
            return await service.answer(req), attempt, ""
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:150]}"
            if attempt < 2:
                await asyncio.sleep(10 * (attempt + 1))
    return None, 2, error


async def run(models: list[str]) -> None:
    cases = load_cases()
    conn = connect(settings.db_path)
    searcher = Searcher(conn)
    searcher.search("warm up")  # load the embedding model before timing
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    summary_rows = []

    for spec in models:
        provider, _, model = spec.partition(":")
        service = AnswerService(conn, searcher, get_llm(provider, model or None))
        out = RESULTS_DIR / f"answers_{model or provider}_{stamp}.csv"
        latencies, passes, errors, retries_total = [], 0, 0, 0
        tokens_in = tokens_out = 0
        by_kind: dict[str, list[bool]] = {}
        with out.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["task", "case_id", "kind", "model", "expected", "status", "passed", "failure_reason",
                        "cited", "latency_ms", "input_tokens", "output_tokens", "retries", "answer"])
            for case in cases:
                req = QueryRequest(question=str(case["question"]), context=case.get("context"),  # type: ignore[arg-type]
                                   create_escalation=False)
                r, retries, error = await answer_with_retry(service, req)
                retries_total += retries
                if r is None:
                    errors += 1
                    by_kind.setdefault(str(case["kind"]), []).append(False)
                    w.writerow(["knowledge", case["id"], case["kind"], model, case["expect"], "ERROR", False,
                                error, "", "", 0, 0, retries, ""])
                    print(f"  {case['id']} ERROR {error}")
                    continue
                g = grade(case, r)
                passes += g.passed
                by_kind.setdefault(str(case["kind"]), []).append(g.passed)
                if r.model:  # cases stopped by the relevance gate never call the model
                    latencies.append(r.latency_ms)
                tokens_in += r.input_tokens
                tokens_out += r.output_tokens
                w.writerow(["knowledge", case["id"], case["kind"], model, case["expect"], r.status, g.passed,
                            g.reason, "|".join(s.article_id for s in r.sources), r.latency_ms,
                            r.input_tokens, r.output_tokens, retries, r.answer.replace("\n", " ")])
                print(f"  {case['id']} {'PASS' if g.passed else 'FAIL'} {r.status:<22} {g.reason}")

        n = len(cases)
        cost = cost_usd(model, tokens_in, tokens_out)
        summary_rows.append({
            "model": model or provider, "passed": f"{passes}/{n} ({passes / n:.0%})",
            "errors": errors, "retries": retries_total,
            "median_ms": int(statistics.median(latencies)) if latencies else 0,
            "p90_ms": int(sorted(latencies)[int(len(latencies) * 0.9) - 1]) if latencies else 0,
            "tokens_per_case": f"{tokens_in // n}/{tokens_out // n}",
            "cost_per_case": f"${cost / n:.5f}" if cost is not None else "no price set",
            "by_kind": {k: f"{sum(v)}/{len(v)}" for k, v in by_kind.items()},
            "csv": str(out.relative_to(TASK_DIR)),
        })

    print()
    for row in summary_rows:
        print(json.dumps(row))
    summary_file = RESULTS_DIR / f"answers_summary_{stamp}.json"
    summary_file.write_text(json.dumps(summary_rows, indent=2), encoding="utf-8")
    print(f"\nSummary saved to {summary_file.relative_to(TASK_DIR)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer quality eval")
    parser.add_argument("--models", nargs="+", default=[f"gemini:{settings.gemini_model}"],
                        help="provider:model, e.g. gemini:gemini-3.5-flash-lite anthropic:claude-haiku-5-5")
    asyncio.run(run(parser.parse_args().models))


if __name__ == "__main__":
    main()
