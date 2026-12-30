# MCTX Benchmarks

**Current report:** [`reports/REPORT.md`](reports/REPORT.md) - regenerate
any time with:

```bash
python benchmark/run_benchmark.py --output benchmark/reports/REPORT.md
```

## Method summary

Three conditions, identical budgets, identical estimator (labeled
`estimated` in every response):

- **A - full-source baseline**: every in-scope text file serialized (what a
  "just paste the repo" approach sends).
- **B - naive chunk baseline**: 800-char chunks, 100-char overlap, BM25
  (FTS5) top-k until budget (a conventional minimal RAG setup).
- **C - MCTX**: compile once, then hybrid retrieval + graph expansion +
  budgeted packing.

Corpus: the `examples/sample-workspace` Acme API (TypeScript + Python auth
flows, docs, config, data, adversarial fixtures) plus 8 synthetic
distractor domains - 46 text sources. Tasks: 10 (8 with labelled
must-have evidence paths, 2 distractors with no evidence, measuring honest
insufficiency).

Metrics reported **together** (never savings without quality): input
tokens, evidence recall (path-level), payload precision (MCTX), sufficiency
status, item counts, compile time.

## Current headline numbers (see report for per-task detail)

| metric | value |
|---|---|
| token reduction vs full-source (A) | **84.8%** |
| token reduction vs naive chunks (B) | **41.9%** |
| evidence recall (labelled tasks) | **1.00** (B: 0.95 - the naive baseline actually misses evidence) |
| payload precision | 0.47 |
| distractor tasks | honest `insufficient`, ~128 tokens each (B sends ~1,950) |
| compile time (46 files) | ~0.1 s |

Both PRD §8.3 go/no-go targets are exceeded on this reference corpus
(≥50% median reduction, recall ≥0.90). The engine improvements that got
here (relevance gate, semantic insufficiency, stemming, compound-index
shadow) are documented in ADR-017 with the failures that motivated them.
This is a *reference benchmark on a small corpus*, not a universal
performance claim - the report's "Honest limitations" section is part of
the result.

## What the benchmark deliberately does NOT claim

- No answer-correctness grading (requires a model harness, future work
  under the evaluation roadmap).
- No latency percentiles (corpus too small to be meaningful, run your own
  on your hardware).
- No amortized cost accounting beyond reporting compile time separately.
