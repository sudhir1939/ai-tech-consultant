# Retrieval findings (input for EVALS.md)

Date: 2026-12-11. Corpus: 1,559 active articles, 6,839 chunks (heading strategy), 6,308 screenshots
(not yet described). Embeddings: BAAI/bge-small-en-v1.5 (local). 24 questions
(`retrieval_questions.jsonl`, 9 "direct" wording, 15 "paraphrase" customer wording), one expected article each.
Raw rows: `results/retrieval_20261211_150423.csv`.

| Method | hit@1 | hit@5 | MRR | median latency |
|---|---|---|---|---|
| keyword (FTS5 BM25, words OR-ed) | 38% | 58% | 0.46 | 212 ms |
| **vector** (cosine) | **54%** | **92%** | **0.69** | **46 ms** |
| hybrid (RRF, equal weights) | 42% | 83% | 0.60 | 246 ms |
| vector + MiniLM-L6 cross-encoder rerank (top 20) | 54% | 88% | 0.70 | 2,418 ms |
| hybrid + MiniLM-L6 rerank | 54% | 88% | 0.70 | 2,571 ms |
| bge-reranker-base | not measured: >10 min for 48 queries on laptop CPU, too slow to use | | | |

**Decision:** vector search is the default. Best hit@5 (what the answer model sees) and fastest.
The reranker added ~2.4 s per query for no measurable gain.

**Why keyword/hybrid lose:** customer wording rarely shares words with article titles
("turn off advertisements" vs "Hiding Banner Ads"), and OR-ing every word lets common words
("site", "members", "page") pull in unrelated articles. Keyword still wins when the customer uses
exact product terms (R05 invoices, R16 default CSS, R24 clone post type).

**Known limitation:** one expected article per question is too strict. Several misses returned another
article that also answers the question (R05 "How To Download Invoices", R07 "User Consent Tools (GDPR
Compliance)", R10 "How to Enable Maps"). Labels were NOT changed after seeing results, to avoid
inflating scores. Next version of the question set should list all acceptable articles, decided before running.

**Remaining misses:** R24 (vector miss: "like Events but called Workshops" retrieves Event articles,
not "How to Clone a Post Type"), R23 (rank 6), R06 (rank 5).
