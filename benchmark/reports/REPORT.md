# MCTX Benchmark Report

- date: 2026-12-29T11:00:07Z
- mctx version: 0.1.0 (format 1.0.0)
- python: 3.12.16 | Linux 5.10.134-013.16.2.kangaroo.al8.x86_64
- token estimator: mctx/conservative-estimator-1 (identical for all three conditions; labeled `estimated`)
- corpus: 46 text sources, 32,446 bytes (sample workspace + 8 synthetic distractor domains)
- compile time: 0.12s (sources: {'indexed': 46, 'blocked': 1})
- tasks: 12 (10 with labelled evidence, 2 distractor tasks with none)

## Method

Three conditions compared under identical token budgets and the same
estimator: **A** full-source dump of every in-scope text file; **B**
naive fixed 800-char/100-overlap chunks retrieved by BM25 (FTS5);
**C** MCTX (structural compilation, hybrid retrieval, graph
expansion, budgeted packing). Evidence recall = fraction of labelled
must-have paths present in the condition's payload. Precision =
fraction of payload items from labelled paths (MCTX only; A is 1.0
by construction, B is unlabelled). Distractor tasks measure honest
insufficiency, not recall.

## Results per task

| task | budget | A full tok | B naive tok | C mctx tok | recall A | recall B | recall C | C prec | C status | C items |
|---|---|---|---|---|---|---|---|---|---|---|
| T1 | 3000 | 8,569 | 2,981 | 2,866 | 1.00 | 1.00 | 1.00 | 0.31 | sufficient | 26 |
| T2 | 2500 | 8,562 | 2,516 | 1,345 | 1.00 | 1.00 | 1.00 | 1.00 | sufficient | 11 |
| T3 | 2500 | 8,566 | 2,457 | 1,752 | 1.00 | 1.00 | 1.00 | 0.33 | sufficient | 12 |
| T4 | 2500 | 8,568 | 2,513 | 1,017 | 1.00 | 1.00 | 1.00 | 0.56 | sufficient | 9 |
| T5 | 2000 | 8,565 | 2,011 | 326 | 1.00 | 1.00 | 1.00 | 0.67 | sufficient | 3 |
| T6 | 2000 | 8,563 | 1,995 | 1,872 | 1.00 | 1.00 | 1.00 | 0.43 | partial | 14 |
| T7 | 2000 | 8,558 | 1,985 | 1,913 | 1.00 | 1.00 | 1.00 | 0.44 | partial | 18 |
| T8 | 1500 | 8,559 | 1,480 | 367 | 1.00 | 1.00 | 1.00 | 0.33 | sufficient | 3 |
| T9 | 2000 | 8,562 | 1,956 | 148 | 1.00 | 1.00 | 1.00 | 0.00 | insufficient | 0 |
| T10 | 2000 | 8,561 | 1,993 | 147 | 1.00 | 1.00 | 1.00 | 0.00 | insufficient | 0 |
| T11 | 3000 | 8,571 | 2,999 | 2,826 | 1.00 | 1.00 | 1.00 | 0.29 | sufficient | 24 |
| T12 | 2000 | 8,565 | 2,012 | 1,059 | 1.00 | 0.50 | 1.00 | 0.30 | sufficient | 10 |

## Aggregate

- total input tokens - A full source: **102,769**
- total input tokens - B naive chunks: **26,898**
- total input tokens - C MCTX: **15,638**
- token reduction C vs A: **84.8%**
- token reduction C vs B: **41.9%**
- average evidence recall (labelled tasks): A 1.00 | B 0.95 | C 1.00
- average payload precision C: 0.47

## Honest limitations

1. This is a small reference corpus (dozens of files), not a
   production-scale evaluation; numbers will differ on other corpora.
2. Token counts use the conservative estimator, not a provider
   tokenizer; relative comparisons hold, absolute values are
   estimates and are labeled as such by the system.
3. Evidence recall is path-level (did the right file's evidence get
   included), not answer correctness; answer grading requires a model
   harness and is out of scope for this deterministic benchmark.
4. The naive baseline is a single reasonable configuration (BM25
   top-k, 800/100 chunks); other configurations may score differently.
5. Compile/index cost is reported (time above) but not amortized into
   the per-task token figures; MCTX pays it once per corpus change.

Reproduce: `python benchmark/run_benchmark.py --output REPORT.md`
