# ADR-011 - Implementation schema hardening

**Decision:** the reference DDL extends the spec's SQL skeleton with CHECK
constraints on every enum column, a `schema_migrations` table, the
`entities`/`entity_links`/`audit_events` tables (in the logical model but
missing from the skeleton), and retrieval-path indexes.
**Status: implemented.**

The most significant addition: `fts_chunks` rows use the owning chunk's
integer `rowid` as their FTS rowid, making index maintenance O(1) integer
operations and letting `verify` prove FTS coverage - the spec's
"deterministic integer FTS row ID mapping" requirement.
