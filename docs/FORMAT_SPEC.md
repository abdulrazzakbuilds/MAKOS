# MCTX `.mctx` Format Specification - v1.0.0

Status: **implemented** by `mctx` 0.1.0 (reference compiler). This document
describes the format as built, the original engineering baseline
(`MCTX_PRD_and_System_Architecture_v1.0.md`) remains the normative design
source for anything not contradicted here.

## 1. Physical representation

A `.mctx` file is a **standard SQLite database file** (not a ZIP, not JSON).

- `PRAGMA application_id = 1296258136` (ASCII `MCTX`, `0x4D435458`)
- `PRAGMA user_version = 10000` (schema `1.0.0`, encoding
  `major*10000 + minor*100 + patch`)
- `PRAGMA journal_mode = WAL` (set at creation)
- All compiler writes occur inside one `BEGIN IMMEDIATE` transaction that
  ends by flipping `active_generation_id`

Reader algorithm (implemented in `mctx/artifact.py`):

1. Open read-only unless a write was explicitly requested.
2. Verify SQLite header and `application_id` → `MCTX_INVALID_ARTIFACT`.
3. Read `user_version`, reject unsupported major versions →
   `MCTX_UNSUPPORTED_FORMAT_VERSION`.
4. Verify required tables and FTS5 usability.
5. Never migrate during read-only open.

## 2. Artifact modes

- **`workspace-index`** (default, only mode in v0.1): extracted text,
  structure, locators, hashes and indexes are stored, original files stay in
  place. `source_blobs` exists in the schema for the future
  `portable-bundle` mode (opt-in source embedding) but the compiler does not
  populate it in v0.1.

## 3. Metadata (`mctx_meta`)

Required keys (JSON-encoded values):

| Key | Meaning |
|---|---|
| `format_name` | `MCTX` |
| `format_version` | `1.0.0` |
| `minimum_reader_version` | `1.0.0` |
| `application_id` | `1296258136` |
| `artifact_id` | random unique id (`mctx_<uuid4hex>`) |
| `artifact_mode` | `workspace-index` |
| `workspace_id` / `workspace_name` | logical workspace identity |
| `created_at` / `updated_at` | RFC 3339 UTC |
| `compiler_name` / `compiler_version` | `mctx-reference-compiler` / version |
| `source_count`, `revision_count`, `unit_count`, `chunk_count` | live counts |
| `active_generation_id` | query-visible committed generation |
| `feature_flags` | `{"fts5": true, "embeddings": false, ...}` |
| `privacy_profile` | declared handling profile (descriptive, not auth) |
| `schema_fingerprint` | hash of table names + DDL |
| `handle_secret` | HMAC key for expansion handles (see §7) |
| `generation_sequence` | monotonic generation counter |
| `git` | optional `{branch, commit, dirty_count}` snapshot info |

## 4. Logical model

Tables (see `src/mctx/schema.py` for the normative DDL with CHECKs and
indexes):

- **Identity**: `workspaces`, `sources` (logical source, visibility label,
  tombstone `deleted_at`), `source_revisions` (immutable, unique on
  `(source_id, content_sha256, extractor_id, extractor_version,
  config_fingerprint)`), `source_blobs`.
- **Evidence**: `extraction_runs`, `units` (semantic/structural units,
  parent-child hierarchy), `chunks` (retrievable evidence with exact text,
  hash, locator, token estimate), `symbols`, `entities`/`entity_links`,
  `facts` (typed claims with evidence chunk), `edges` (typed relationships
  with provenance + confidence).
- **Derivations**: `derivations`, `summaries` (L0–L3, must cite a
  derivation), `embeddings` (schema present, unused in v0.1).
- **Control**: `profiles`, `index_generations`, `generation_members`,
  `audit_events`, `schema_migrations`, `mctx_meta`.

### Identity recipes (deterministic, frozen namespace)

```
source_id          = uuid5(NS, "source:" + workspace_id + "\0" + logical_uri)
source_revision_id = uuid5(NS, "revision:" + sha256(source_id, content_sha256,
                            extractor_id, extractor_version, config_fp))
unit_id            = uuid5(NS, "unit:" + sha256(revision_id, unit_kind,
                            canonical_locator_json))
chunk_id           = uuid5(NS, "chunk:" + sha256(revision_id, extractor_id,
                            extractor_version, locator_json, content_sha256))
generation_id      = uuid5(NS, "generation:" + artifact_id + member_fp + seq)
```

NS = `8f14e45f-ceea-4b6b-9a1b-2b0a6a5d3f11` (frozen, changing it is a
format-level breaking change). Determinism makes re-ingestion idempotent and
is covered by tests.

## 5. Locators

Structured, kind-specific (`src/mctx/locator.py`): `file`, `text_range`,
`document_section` (with `heading_path`), `code_symbol`, `json_path`,
`yaml_path`, `toml_path`, `csv_range`. Every locator is validated on
creation, chunk array indexes are never used as identity.

## 6. Generations (atomicity model)

An *index generation* is an immutable snapshot: `generation_members` maps
each source to the revision visible in that generation. Compilation:

1. Discover → gate → fingerprint → extract → validate IR (all outside the
   write transaction, per-file failures are contained and reported).
2. One `BEGIN IMMEDIATE` transaction: persist new revisions/units/chunks/
   symbols/facts/edges + FTS rows, tombstone deletions, insert the new
   generation + members, run integrity validation (member counts, FTS
   coverage, FK check, orphan check), retire the previous generation, update
   `active_generation_id` and meta counts, append an audit event, COMMIT.

A crash or exception at any point rolls back everything, readers never see a
half-built index (verified by failure-injection tests). Unchanged-content
recompiles reuse existing revisions, a no-change compile does not create a
generation at all.

**FTS mapping**: `fts_chunks` rows use the owning `chunks.rowid` as their
FTS rowid, so index maintenance is an O(1) integer operation and
`verify` can prove FTS coverage.

**FTS compound-split shadow (ADR-017)**: the indexed `text_content`,
`title` and `qualified_name` columns store the exact text followed by a
copy with `[_\-.:]+` separators replaced by spaces. FTS5's unicode61
tokenizer treats `key_rotation_days` as one token, which makes the words
inside compound identifiers unsearchable, the shadow copy lets BM25 match
them while exact-phrase matching on the original is unchanged. The
relational `chunks.text_content` always stores the exact evidence text.

## 7. Expansion handles

`expand_handle` is an HMAC-SHA256-signed, base64url token binding
`{context_id, artifact_id, generation_id, query, query fingerprint,
visibility set, item chunk ids, expiry}`. Signed with the artifact-local
`handle_secret` (random at creation, stored in the artifact). Handles are
**integrity tokens, not authorization**: every expansion re-applies the
caller's current visibility policy. TTL default: 1 hour.

## 8. Verification (`mctx verify`)

Checks: application id, schema version, `PRAGMA integrity_check`,
`PRAGMA foreign_key_check`, active generation validity, member-revision
existence, FTS coverage vs. chunks, metadata counts vs. actual counts, and
(deep mode) sampled chunk-hash recomputation and locator validation. Exit
code 3 on failure, full JSON report either way.

## 9. Concurrency and retention

- Concurrent readers + one coordinated writer per artifact (SQLite WAL).
- Do not place an artifact on network filesystems (WAL caveat).
- `mctx prune --keep N` retires generations beyond the newest N and cascades
  now-unreferenced revisions/units/chunks/FTS rows, with
  `PRAGMA defer_foreign_keys` for hierarchy-safe deletion.
