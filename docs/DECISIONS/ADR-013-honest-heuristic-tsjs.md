# ADR-013 — TS/JS extraction ships as an honestly-labeled heuristic

**Decision:** v0.1 ships a string/comment-aware structural scanner for
TS/JS instead of requiring tree-sitter. Every emitted unit carries
provenance `parser_heuristic`, confidence < 1.0, and a standing bundle
warning; `parse_coverage` counts unclassified statements.
**Status: implemented.**

Rationale: a working, honest heuristic beats a hard dependency for an MVP;
tree-sitter can be added as a *new extractor id* later — revision identity
includes extractor identity, so the upgrade re-extracts cleanly with no
format change. Known limits are enumerated in EXTRACTOR_SDK.md.
