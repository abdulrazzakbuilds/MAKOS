# MCTX Canonical IR Specification — ir_version 1.0.0

The IR is the stable contract between extractors and the compiler
(`src/mctx/ir.py`). Extractors never write to artifact storage — they return
an `ExtractionBundle` which the compiler validates and persists.

## Records

| Record | Required fields | Notes |
|---|---|---|
| `SourceDescriptor` | `logical_uri`, `display_name`, `media_type`, `sha256`, `size_bytes` | plus assigned `source_id`, `source_revision_id`, `source_kind`, `visibility_label` |
| `ContextUnit` | `unit_id`, `unit_kind`, `locator`, `content_sha256`, `is_derived` | units without distinct text (e.g. a file container) hash the full source content; derived units must cite `derivation_id` |
| `EvidenceChunk` | `chunk_id`, `unit_id`, `chunk_kind`, `text_content`, `content_sha256`, `locator` | `token_estimate` filled by the shared estimator |
| `SymbolRecord` | `symbol_id`, `unit_id`, `name`, `symbol_kind` | `confidence` in [0,1]; `semantic_provider` names the provenance (`ast`, `heuristic_scanner`, …) |
| `FactRecord` | `fact_id`, `subject`, `predicate`, `value`, `value_type`, `evidence_chunk_id` | facts always cite an evidence chunk in the same bundle |
| `EdgeRecord` | `edge_id`, endpoints, `edge_type`, `provenance_type` | `provenance_type` ∈ `structural`, `parser_derived`, `parser_heuristic`, `compiler_derived`, `model_derived`; heuristic edges must declare confidence |

## Validation rules (enforced in `ExtractionBundle.validate`)

- `ir_version` must equal `1.0.0`.
- Unit ids unique; parent references resolve inside the bundle.
- Chunk ids unique; every chunk's unit exists in the bundle.
- Symbols reference known units; facts reference known chunks.
- Locators validate per kind (required fields, non-negative integers,
  non-inverted ranges).
- `content_sha256` is a 64-hex SHA-256 in every unit/chunk.
- `parse_coverage` (when present) is within [0, 1].

## Provenance honesty rules

- Python extraction uses the stdlib `ast` — confidence 1.0,
  `semantic_provider="ast"`.
- TS/JS extraction uses the structural heuristic scanner — confidence
  0.5–0.9, `semantic_provider="heuristic_scanner"`, plus a standing bundle
  warning (`heuristic_parser`). See EXTRACTOR_SDK.md.
- Import edges carry `provenance_type="parser_derived"` (Python, from AST)
  or `"parser_heuristic"` (TS/JS) with explicit confidence.
- Extractors must never mutate source data or write to the artifact; the
  compiler enforces containment (one file's failure never aborts the job).

## Serialization

Bundles serialize via `dataclasses.asdict` (stable field order, canonical
JSON available through `mctx.hashing.canonical_json` for fingerprinting).
The JSON Schema in `schemas/ir.schema.json` is shipped for external tooling;
runtime validation is the code-based validator above (kept in sync by
tests).
