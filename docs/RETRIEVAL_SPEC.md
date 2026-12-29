# MCTX Retrieval Specification

Pipeline (implemented in `src/mctx/retrieval/`):

```
authorize → pin generation → normalize query → channels (exact, lexical,
structural) → visibility+scope filter → detail-level filter → RRF fusion +
term coverage + task boosts → collapse overlaps → bounded graph expansion →
budget packing → sufficiency → bundle (+ expansion handle)
```

## Query normalization

Deterministic, no model calls: word terms (English stopwords removed — a
documented ranking decision), quoted phrases preserved, camelCase/snake_case
identifiers and path-like tokens become exact-match candidates. The FTS5
MATCH expression phrase-quotes every term, so user input can never inject
MATCH operators (injection-safe by construction, tested).

## Channels (ADR-004: lexical is mandatory, vectors optional/absent in v0.1)

| channel | signal |
|---|---|
| exact | symbol name / qualified name / unit qname / path equality and case variants |
| lexical | FTS5 BM25 over `fts_chunks`, joined to the pinned generation + visibility filter |
| structural | unit title / qualified-name LIKE matches (sections, outlines, tables) |

Every channel filters to the caller's visible sources and the pinned
generation *before* candidates exist (invariant I-03).

## Ranking

`score = exact_base·1[exact] + rrf_weight·Σ_ch 1/(60+rank) +
term_coverage_weight·(matched terms / terms)` × task/source-kind affinity,
plus bounded shape bonuses (signature > body, outlines, symbols) and graph
terms. Defaults live in `RankingConfig` and are profile-overridable. RRF
constant k=60 (documented). These weights are *defaults validated on the
reference benchmark*, not claimed universal — the architecture's warning
about hardcoded weights applies and the benchmark is the tuning evidence.

Overlaps collapse: per unit, at most two complementary chunk kinds
(signature+body, or one body+docstring) survive; a `file_outline` is dropped
when its own file's chunks are already included.

## Graph expansion (bounds, all configurable)

max_hops (default 1) · per-hop limit 10 · per-node fan-out 5 · edge-type
allowlist (`imports`, `references`, `tested_by`, `parent`) · cycle detection
· visibility check per node. Module pseudo-nodes (`module:<path>`) resolve
to file units with relative-import resolution and dot-boundary suffix
matching. Reverse import edges from test-path files surface as `tested_by`.
Expanded candidates inherit the seed's score decaying by hop
(`score·0.5^hop`) so dependencies of the best match outrank unrelated
lexical noise.

## Detail levels (progressive disclosure)

- `map`: file outlines, imports, front matter
- `structure`: + signatures, config keys, docstrings, paragraphs, tables
- `evidence`: everything (exact bodies, table rows, …)

## Token packer (architecture 18)

Budget applies to the **complete serialized envelope** — header, item
headers, fences, omissions footer — counted with the active accountant and
never exceeded (tested). A safety margin (default 5%) is reserved first.
Selection:

1. **mandatory**: signatures of exact-matched symbols are placed first;
2. **phase 1**: candidates ≥ 50% of the best non-exact score (core
   relevance, uncapped);
3. **phase 2**: candidates ≥ 10% of that base fill the remaining budget
   under a per-source cap (default 6) for diversity;
4. an item that does not fit is skipped (greedy with skip-and-continue) and
   reported; below-floor items are reported as low relevance; over-cap as
   diversity-capped.

Floors are relative to the best **non-exact** score so a ~100-point exact
hit cannot push every lexical result below the floor. Omissions are always
reported with reason counts. A semantic unit is never split to make it fit
(omit-with-reason instead).

## Sufficiency states

| status | when |
|---|---|
| `sufficient` | evidence found, mandatory coverage kept, no core truncation |
| `partial` | e.g. code task with no code evidence, exact signature dropped, or core evidence truncated by budget |
| `insufficient` | no matching evidence at all (distractor queries — the engine says "insufficient" rather than padding) |

## Envelope

`render()` returns the exact string that was token-counted. Its header
labels content as untrusted data (prompt-injection mitigation) and carries
context/generation ids, the query, and the accounting method. Items show
title, kind, path:lines, revision suffix and retrieval reasons.

## Expansion

`expand(handle, additional_budget)` re-runs retrieval for the handle's
bound query under the caller's *current* visibility policy, returns a new
bundle chained to the parent context id. Handles are HMAC-signed and expire
(default 1h); they are integrity tokens, not authorization (SECURITY.md).
