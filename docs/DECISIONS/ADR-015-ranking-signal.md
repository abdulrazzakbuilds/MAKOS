# ADR-015 — Ranking = RRF + term coverage; stopword filtering

**Decision:** pure rank-order RRF proved insufficient on the reference
benchmark (recall 0.57): BM25 magnitude was invisible and stopword-heavy
OR-queries buried discriminative terms. The fix (recall 0.95): remove a
small deterministic English stopword list from lexical terms, and add a
term-coverage signal (fraction of query terms present in candidate
text/title) alongside RRF, with graph neighbors inheriting seed score
decaying by hop (0.5^hop).
**Status: implemented, benchmark-driven, weights remain
`RankingConfig`-overridable and documented as reference-tuned, not
universal.**
