""".mctx v1 SQL schema, pragmas and schema fingerprint.

This is the implementation-grade evolution of the SQL skeleton in the format
specification. Differences from the skeleton are deliberate and recorded in
``docs/DECISIONS/ADR-011-implementation-schema.md``:

* ``CHECK`` constraints on every enum-like column;
* ``schema_migrations`` table for explicit, auditable migrations;
* ``fts_chunks`` rows use ``chunks.rowid`` as their FTS rowid so deletes and
  updates are O(1) integer operations (the spec's "deterministic integer FTS
  row ID mapping");
* added ``entities``/``entity_links`` (present in the logical model, missing
  from the skeleton) and ``audit_events``;
* extra indexes required by the retrieval queries.

Reader compatibility contract (format 1.x): a reader MUST accept any schema
``user_version`` whose major version matches its own; minor versions may add
NULL-able columns or new tables. See ``artifact.py`` for the open algorithm.
"""

from __future__ import annotations

# --- Identification constants (FORMAT_SPEC 13.2) ---------------------------

APPLICATION_ID = 1296258136  # ASCII 'MCTX' == 0x4D435458
FORMAT_NAME = "MCTX"
FORMAT_VERSION = "1.0.0"
MINIMUM_READER_VERSION = "1.0.0"

# user_version encodes schema major*10000 + minor*100 + patch
SCHEMA_VERSION_1_0_0 = 10000
SUPPORTED_SCHEMA_VERSIONS = (10000,)


def encode_user_version(major: int, minor: int, patch: int) -> int:
    return major * 10000 + minor * 100 + patch


def decode_user_version(value: int) -> tuple[int, int, int]:
    return value // 10000, (value // 100) % 100, value % 100


# --- DDL ---------------------------------------------------------------------

DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version     INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mctx_meta (
  key         TEXT PRIMARY KEY,
  value_json  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
  workspace_id   TEXT PRIMARY KEY,
  name           TEXT NOT NULL,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  source_id           TEXT PRIMARY KEY,
  workspace_id        TEXT NOT NULL REFERENCES workspaces(workspace_id),
  logical_uri         TEXT NOT NULL,
  display_name        TEXT NOT NULL,
  source_kind         TEXT NOT NULL,
  media_type          TEXT,
  current_revision_id TEXT,
  visibility_label    TEXT NOT NULL DEFAULT 'workspace'
      CHECK (visibility_label IN ('public','workspace','restricted','confidential')),
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  deleted_at          TEXT,
  UNIQUE (workspace_id, logical_uri)
);

CREATE TABLE IF NOT EXISTS source_revisions (
  source_revision_id TEXT PRIMARY KEY,
  source_id          TEXT NOT NULL REFERENCES sources(source_id),
  content_sha256     TEXT NOT NULL CHECK (length(content_sha256) = 64),
  size_bytes         INTEGER NOT NULL CHECK (size_bytes >= 0),
  modified_at        TEXT,
  connector_revision TEXT,
  extractor_id       TEXT NOT NULL,
  extractor_version  TEXT NOT NULL,
  config_fingerprint TEXT NOT NULL,
  status             TEXT NOT NULL
      CHECK (status IN ('committed','staged','failed')),
  created_at         TEXT NOT NULL,
  UNIQUE (source_id, content_sha256, extractor_id, extractor_version, config_fingerprint)
);

CREATE TABLE IF NOT EXISTS source_blobs (
  blob_id            TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  sha256             TEXT NOT NULL,
  media_type         TEXT,
  compression        TEXT NOT NULL DEFAULT 'none' CHECK (compression IN ('none','zlib')),
  bytes              BLOB NOT NULL,
  UNIQUE (source_revision_id, sha256)
);

CREATE TABLE IF NOT EXISTS extraction_runs (
  run_id             TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  extractor_id       TEXT NOT NULL,
  extractor_version  TEXT NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('ok','partial','failed')),
  started_at         TEXT NOT NULL,
  finished_at        TEXT,
  warnings_json      TEXT NOT NULL DEFAULT '[]',
  error_json         TEXT
);

CREATE TABLE IF NOT EXISTS units (
  unit_id            TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  parent_unit_id     TEXT REFERENCES units(unit_id),
  unit_kind          TEXT NOT NULL,
  title              TEXT,
  qualified_name     TEXT,
  language           TEXT,
  locator_json       TEXT NOT NULL,
  content_sha256     TEXT,
  is_derived         INTEGER NOT NULL DEFAULT 0 CHECK (is_derived IN (0,1)),
  trust_class        TEXT NOT NULL DEFAULT 'source_evidence'
      CHECK (trust_class IN ('source_evidence','derived','inferred')),
  attributes_json    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_units_revision ON units(source_revision_id);
CREATE INDEX IF NOT EXISTS idx_units_parent   ON units(parent_unit_id);

CREATE TABLE IF NOT EXISTS chunks (
  chunk_id           TEXT PRIMARY KEY,
  unit_id            TEXT NOT NULL REFERENCES units(unit_id),
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  chunk_kind         TEXT NOT NULL,
  text_content       TEXT NOT NULL,
  content_sha256     TEXT NOT NULL CHECK (length(content_sha256) = 64),
  token_estimate     INTEGER,
  locator_json       TEXT NOT NULL,
  ordinal            INTEGER NOT NULL DEFAULT 0,
  created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_revision ON chunks(source_revision_id);
CREATE INDEX IF NOT EXISTS idx_chunks_unit      ON chunks(unit_id);

CREATE TABLE IF NOT EXISTS symbols (
  symbol_id          TEXT PRIMARY KEY,
  unit_id            TEXT NOT NULL REFERENCES units(unit_id),
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  name               TEXT NOT NULL,
  qualified_name     TEXT,
  symbol_kind        TEXT NOT NULL,
  language           TEXT,
  signature          TEXT,
  semantic_provider  TEXT,
  confidence         REAL
);
CREATE INDEX IF NOT EXISTS idx_symbols_name      ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_qualified ON symbols(qualified_name);

CREATE TABLE IF NOT EXISTS entities (
  entity_id     TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  entity_kind   TEXT,
  description   TEXT,
  attributes_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS entity_links (
  entity_id  TEXT NOT NULL REFERENCES entities(entity_id),
  chunk_id   TEXT NOT NULL REFERENCES chunks(chunk_id),
  PRIMARY KEY (entity_id, chunk_id)
);

CREATE TABLE IF NOT EXISTS facts (
  fact_id            TEXT PRIMARY KEY,
  subject            TEXT NOT NULL,
  predicate          TEXT NOT NULL,
  value_json         TEXT NOT NULL,
  value_type         TEXT NOT NULL,
  evidence_chunk_id  TEXT NOT NULL REFERENCES chunks(chunk_id),
  confidence         REAL,
  is_derived         INTEGER NOT NULL DEFAULT 0 CHECK (is_derived IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_facts_subject ON facts(subject);

CREATE TABLE IF NOT EXISTS edges (
  edge_id            TEXT PRIMARY KEY,
  from_node_id       TEXT NOT NULL,
  to_node_id         TEXT NOT NULL,
  edge_type          TEXT NOT NULL,
  evidence_chunk_id  TEXT REFERENCES chunks(chunk_id),
  provenance_type    TEXT NOT NULL CHECK (provenance_type IN
      ('structural','parser_derived','parser_heuristic','compiler_derived','model_derived')),
  confidence         REAL,
  attributes_json    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_edges_from_type ON edges(from_node_id, edge_type);
CREATE INDEX IF NOT EXISTS idx_edges_to_type   ON edges(to_node_id, edge_type);

CREATE TABLE IF NOT EXISTS derivations (
  derivation_id          TEXT PRIMARY KEY,
  output_unit_id         TEXT REFERENCES units(unit_id),
  derivation_type        TEXT NOT NULL,
  algorithm_id           TEXT NOT NULL,
  algorithm_version      TEXT NOT NULL,
  model_id               TEXT,
  prompt_version         TEXT,
  input_revision_set_json TEXT NOT NULL,
  input_hash_set_json    TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('valid','stale','invalid')),
  created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summaries (
  summary_id     TEXT PRIMARY KEY,
  scope_kind     TEXT NOT NULL,
  scope_id       TEXT NOT NULL,
  level          TEXT NOT NULL CHECK (level IN ('L0','L1','L2','L3')),
  text_content   TEXT NOT NULL,
  derivation_id  TEXT NOT NULL REFERENCES derivations(derivation_id),
  content_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS embeddings (
  embedding_id  TEXT PRIMARY KEY,
  target_kind   TEXT NOT NULL,
  target_id     TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  model_id      TEXT NOT NULL,
  dimensions    INTEGER NOT NULL,
  encoding      TEXT NOT NULL,
  vector_bytes  BLOB NOT NULL,
  created_at    TEXT NOT NULL,
  UNIQUE (target_kind, target_id, content_sha256, model_id)
);

CREATE TABLE IF NOT EXISTS profiles (
  profile_id   TEXT NOT NULL,
  version      INTEGER NOT NULL,
  name         TEXT NOT NULL,
  profile_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  PRIMARY KEY (profile_id, version)
);

CREATE TABLE IF NOT EXISTS index_generations (
  generation_id        TEXT PRIMARY KEY,
  status               TEXT NOT NULL CHECK (status IN
      ('staging','active','retired','abandoned')),
  created_at           TEXT NOT NULL,
  committed_at         TEXT,
  source_count         INTEGER NOT NULL DEFAULT 0,
  unit_count           INTEGER NOT NULL DEFAULT 0,
  chunk_count          INTEGER NOT NULL DEFAULT 0,
  integrity_report_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_generations_status ON index_generations(status);

CREATE TABLE IF NOT EXISTS generation_members (
  generation_id      TEXT NOT NULL REFERENCES index_generations(generation_id),
  source_id          TEXT NOT NULL REFERENCES sources(source_id),
  source_revision_id TEXT NOT NULL REFERENCES source_revisions(source_revision_id),
  PRIMARY KEY (generation_id, source_id)
);
CREATE INDEX IF NOT EXISTS idx_gen_members_revision ON generation_members(source_revision_id);

CREATE TABLE IF NOT EXISTS audit_events (
  event_id     TEXT PRIMARY KEY,
  occurred_at  TEXT NOT NULL,
  actor        TEXT NOT NULL,
  action       TEXT NOT NULL,
  subject      TEXT,
  details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks USING fts5(
  chunk_id UNINDEXED,
  title,
  qualified_name,
  text_content,
  tokenize = 'unicode61'
);
"""

REQUIRED_TABLES = (
    "mctx_meta",
    "workspaces",
    "sources",
    "source_revisions",
    "source_blobs",
    "extraction_runs",
    "units",
    "chunks",
    "symbols",
    "entities",
    "entity_links",
    "facts",
    "edges",
    "derivations",
    "summaries",
    "embeddings",
    "profiles",
    "index_generations",
    "generation_members",
    "audit_events",
    "schema_migrations",
    "fts_chunks",
)


def table_fingerprint(conn) -> str:
    """Stable fingerprint of the logical schema.

    Computed from table names + their CREATE statements (normalized), so a
    reader can detect an unexpected schema even when user_version matches.
    """
    import hashlib

    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    h = hashlib.sha256()
    for name, sql in rows:
        h.update(name.encode("utf-8"))
        h.update(b"\x00")
        h.update((sql or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


EXPECTED_TABLE_FINGERPRINT_NOTE = (
    "The fingerprint is informational for v1 (single schema version); "
    "migrations compare it in later versions."
)
