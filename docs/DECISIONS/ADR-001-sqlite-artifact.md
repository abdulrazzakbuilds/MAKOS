# ADR-001 — `.mctx` is a SQLite-based artifact

**Decision:** use a standard SQLite database file with MCTX application ID
(1296258136) and schema user_version (10000). **Status: adopted,
implemented, tested.**

Reasoning: relational queries, transactions, one-file portability, FTS5.
A custom binary format adds maintenance burden; a plain-text package cannot
support robust incremental indexed updates.

Consequences: readers require SQLite+FTS5; one coordinated writer per
artifact; server deployments with multi-writer needs keep `.mctx` as the
interchange format and use server-side storage (not attempted in v0.1).
