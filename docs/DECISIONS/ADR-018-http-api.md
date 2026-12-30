# ADR-018 - HTTP API: local-first service, deployment-owned auth

**Decision:** ship the blueprint's HTTP API as an optional FastAPI extra
(`pip install mctx[server]`) with a thread-safe artifact registry,
per-artifact write locks, and the standard MCTX error contract mapped to
HTTP status codes. **Status: implemented, endpoints under /v1 with
auto-generated OpenAPI.**

Key points:

- **Local-first**: the server manages artifacts on its own machine.
  Caller authentication/authorization is deliberately a DEPLOYMENT
  responsibility (front with gateway/IdP). `--read-only` disables the
  index/refresh endpoints for retrieval-only deployments, the Docker
  image defaults to read-only.
- **One writer per artifact**: compiles serialize through a
  per-artifact threading.Lock, reads are concurrent (SQLite WAL).
- **Stored source roots**: `mctx add` / `POST .../index` register roots
  in artifact metadata so refresh needs no paths - the same mechanism
  the MCP `mctx_refresh` tool uses (itself gated behind
  `serve --allow-refresh`, keeping write tools separately permissioned
  per the blueprint).
- FastAPI stays an optional dependency: the import lives behind the
  extra, the core remains stdlib-only (ADR-012).
