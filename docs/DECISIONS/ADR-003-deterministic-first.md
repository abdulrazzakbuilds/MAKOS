# ADR-003 — Deterministic extraction precedes LLM enrichment

**Decision:** parsers, hashes, schemas and source metadata are the
baseline; LLM enrichment is optional and absent in v0.1.
**Status: adopted, implemented** (zero LLM calls anywhere in the engine).

Consequences: early extraction is less semantically rich; enrichment can be
added later without replacing exact facts (derivations table ready).
