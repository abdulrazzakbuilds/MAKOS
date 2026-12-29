# ADR-017 — Retrieval quality v2: relevance gate, semantic insufficiency, stemming, FTS compound shadow

**Decision:** four benchmark-driven improvements to the retrieval engine,
each fixing a measured failure on the labelled reference benchmark, plus
one benchmark fix. **Status: implemented; recall 0.94 -> 1.00, precision
0.40 -> 0.47, reduction vs naive 20.7% -> 41.9%.**

## The failures (all found by the benchmark, not by introspection)

1. **One-term stragglers flooded bundles.** OR-style lexical matching
   returns candidates matching a single common term (e.g. "return"); RRF
   rank alone let them displace true evidence (T3's target section ranked
   22nd behind 8 distractor bodies). *Fix:* the packer drops hop-0
   candidates whose term coverage is below max(0.25, 0.6 x best coverage);
   exact matches and graph neighbors are exempt; dropped counts appear in
   omissions as `relevance_gate`.
2. **Distractor queries returned topical filler.** Insufficiency
   triggered only on empty retrieval. *Fix:* when the query has >= 3
   discriminative terms, no exact match, and no candidate matches >= 2
   terms, return an explicit `insufficient` bundle (header-only,
   ~128 tokens) instead of ~1,900 tokens of stragglers.
3. **Exact-substring term matching missed morphological variants.**
   "tokens" did not match "token"; "validation" did not match
   "validate" - dropping true evidence (T2 session.py, T7 tests).
   *Fix:* deterministic light stemming (plural/-ed/-ing variants) plus a
   shared 6-character-prefix rule; source paths join text/title in
   coverage matching (a query about "configuration" should match
   config/ files).
4. **Compound identifiers were unsearchable.** FTS5 unicode61 treats
   `key_rotation_days` as one token, so "rotation" could never match it -
   the app.yaml evidence was unreachable. *Fix:* the compiler indexes a
   compound-split shadow copy (separators -> spaces) alongside exact text
   in `fts_chunks`; the relational `chunks.text_content` always keeps
   exact evidence. Related: the TS/JS extractor gained a const/let/var
   matcher (single-line constants emit one chunk to keep deterministic
   chunk ids unique).
5. **Fragile channel cutoffs.** A hard lexical top-50 made borderline
   evidence slip in/out depending on what else matched. *Fix:* candidate
   limits widened (120 lexical / 60 structural); precision is enforced
   downstream by the gate, not by starving the pool.

## Benchmark fix (documented, not hidden)

The original distractor tasks (T9/T10) asked about topics the synthetic
corpus actually documented (billing, recommendations) - they were
answerable from filler, so "insufficient" was unreachable by design
error. The distractors now ask about topics absent from the corpus
(dental insurance, parking permits). Two cross-source tasks (T11/T12)
were added from the blueprint workload list. The runner now hard-fails
if any source fails to index (a duplicate-chunk-id bug in the const
extractor was caught exactly this way).

## Numbers (12-task benchmark, 10 labelled)

| metric | before | after |
|---|---|---|
| evidence recall (labelled) | 0.94 | **1.00** |
| payload precision | 0.40 | 0.47 |
| token reduction vs full-source | 79.7% | 84.8% |
| token reduction vs naive chunks | 20.7% | 41.9% |
| distractor tasks | ~1,900 tok "partial" | ~128 tok "insufficient" |

Ablation (gate active in all conditions): RRF-only 0.85 recall ->
+stopwords 0.95 -> +term coverage 1.00.
