"""Measure which search method finds the right article.

Input: evaluation/retrieval_questions.jsonl, one question per line:
  {"id": "R01", "question": "...", "expected": ["12000001965"], "kind": "direct"}

For each method (keyword, vector, hybrid) we record:
  hit@1  - the right article is the first result
  hit@5  - the right article is somewhere in the top 5 (what the answer model will see)
  MRR    - mean of 1/rank of the first right article (1.0 = always first)
  ms     - median search time

Every row is saved to evaluation/results/retrieval_<timestamp>.csv, failures included.

Run:  python -m kb.evaluation.retrieval_eval
"""

from __future__ import annotations

import csv
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from ..config import TASK_DIR, settings
from ..db import connect
from ..retrieval.search import Searcher

QUESTIONS = TASK_DIR / "evaluation" / "retrieval_questions.jsonl"
RESULTS_DIR = TASK_DIR / "evaluation" / "results"
METHODS = ("keyword", "vector", "hybrid")
K = 5


def load_questions(path: Path = QUESTIONS) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def first_rank(article_ids: list[str], expected: set[str]) -> int | None:
    """1-based rank of the first expected article among unique articles, or None."""
    unique = list(dict.fromkeys(article_ids))
    for rank, aid in enumerate(unique, start=1):
        if aid in expected:
            return rank
    return None


def main() -> None:
    questions = load_questions()
    searcher = Searcher(connect(settings.db_path))
    searcher.search("warm up", method="vector")  # first call loads the model; don't time it

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"retrieval_{datetime.now():%Y%m%d_%H%M%S}.csv"
    summary: dict[str, dict[str, list[float]]] = {m: {"hit1": [], "hit5": [], "rr": [], "ms": []} for m in METHODS}

    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["case_id", "kind", "method", "question", "expected", "rank", "top_titles", "latency_ms"])
        for q in questions:
            expected = set(q["expected"])  # type: ignore[arg-type]
            for method in METHODS:
                start = time.perf_counter()
                hits = searcher.search(str(q["question"]), method=method, k=20)
                ms = (time.perf_counter() - start) * 1000
                rank = first_rank([h.article_id for h in hits], expected)
                s = summary[method]
                s["hit1"].append(1.0 if rank == 1 else 0.0)
                s["hit5"].append(1.0 if rank is not None and rank <= K else 0.0)
                s["rr"].append(1.0 / rank if rank else 0.0)
                s["ms"].append(ms)
                titles = list(dict.fromkeys(h.title for h in hits))[:3]
                writer.writerow([q["id"], q.get("kind", ""), method, q["question"], "|".join(expected),
                                 rank or "miss", " || ".join(titles), round(ms, 1)])

    print(f"{len(questions)} questions. Rows saved to {out.relative_to(TASK_DIR)}\n")
    print(f"{'method':<8} {'hit@1':>6} {'hit@5':>6} {'MRR':>6} {'median ms':>10}")
    for method, s in summary.items():
        print(
            f"{method:<8} {statistics.mean(s['hit1']):>6.0%} {statistics.mean(s['hit5']):>6.0%}"
            f" {statistics.mean(s['rr']):>6.2f} {statistics.median(s['ms']):>10.0f}"
        )


if __name__ == "__main__":
    main()
