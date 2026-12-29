"""MCTX HTTP API server (blueprint section 11.1) - optional extra.

Run:  mctx serve-http ./artifacts-dir --host 127.0.0.1 --port 8000
   or: uvicorn mctx.server:create_app --factory

Endpoints (versioned under /v1, JSON in/out, OpenAPI at /docs):

  POST /v1/artifacts                      create + register an artifact
  GET  /v1/artifacts                      list registered artifacts
  GET  /v1/artifacts/{id}/stats           counts, freshness, size
  POST /v1/artifacts/{id}/index           compile sources (initial)
  POST /v1/artifacts/{id}/refresh         incremental refresh (stored roots)
  POST /v1/artifacts/{id}/retrieve        budgeted context bundle
  POST /v1/artifacts/{id}/expand          expand a prior handle
  GET  /v1/artifacts/{id}/sources         source catalogue
  GET  /v1/artifacts/{id}/chunks/{chunk}  exact stored chunk by id
  POST /v1/artifacts/{id}/verify          integrity verification

Design (ADR-018):
* local-first: the server manages artifacts on the machine it runs on;
  caller authentication/authorization is a DEPLOYMENT responsibility
  (front it with your gateway/IdP). Do not expose this port directly to
  untrusted networks.
* one writer per artifact: compiles are serialized through a per-artifact
  lock; reads run concurrently (SQLite WAL).
* errors follow the MCTX error contract: {"error": {code, message,
  retryable, details?}} with mapped HTTP status codes.
* FastAPI/uvicorn are optional dependencies (``pip install mctx[server]``)
  so the core stays dependency-free.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .errors import InvalidArtifactError, MCTXError
from .retrieval.engine import ALL_VISIBILITIES
from .sdk import MCTXClient
from .verify import verify_artifact

_STATUS_BY_CODE = {
    "MCTX_INVALID_ARTIFACT": 400,
    "MCTX_UNSUPPORTED_FORMAT_VERSION": 400,
    "MCTX_INVALID_PROFILE": 400,
    "MCTX_INVALID_IR": 400,
    "MCTX_INVALID_LOCATOR": 400,
    "MCTX_TOKEN_BUDGET_TOO_SMALL": 400,
    "MCTX_HANDLE_INVALID": 400,
    "MCTX_SOURCE_ACCESS_DENIED": 403,
    "MCTX_POLICY_BLOCKED": 403,
    "MCTX_GENERATION_NOT_READY": 409,
    "MCTX_SOURCE_CHANGED": 409,
    "MCTX_EXTRACTOR_TIMEOUT": 504,
}


class ArtifactRegistry:
    """Thread-safe registry of artifacts with per-artifact write locks
    (single coordinated writer per artifact; fresh per-request SQLite
    connections so FastAPI worker threads never share a connection)."""

    def __init__(self) -> None:
        self._paths: dict[str, Path] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def register_create(self, path: str, workspace: str) -> MCTXClient:
        client = MCTXClient(path)
        try:
            client.create_workspace(workspace)
            artifact_id = client.open().artifact_id
        finally:
            client.close()
        resolved = Path(path)
        with self._guard:
            self._paths[artifact_id] = resolved
            self._locks[artifact_id] = threading.Lock()
        return MCTXClient(resolved)

    def register(self, path: str) -> MCTXClient:
        with MCTXClient(path) as probe:
            artifact_id = probe.open(readonly=True).artifact_id
        resolved = Path(path)
        with self._guard:
            if artifact_id not in self._paths:
                self._paths[artifact_id] = resolved
                self._locks[artifact_id] = threading.Lock()
            return MCTXClient(self._paths[artifact_id])

    def get(self, artifact_id: str) -> MCTXClient:
        with self._guard:
            path = self._paths.get(artifact_id)
        if path is None:
            raise InvalidArtifactError(
                f"artifact not registered: {artifact_id}")
        return MCTXClient(path)

    def lock(self, artifact_id: str) -> threading.Lock:
        with self._guard:
            return self._locks[artifact_id]

    def list(self) -> list[dict[str, Any]]:
        with self._guard:
            items = list(self._paths.items())
        out = []
        for artifact_id, path in items:
            with MCTXClient(path) as client:
                stats = client.stats()
            out.append({
                "artifact_id": artifact_id,
                "path": str(path),
                "workspace": stats.get("workspace"),
                "active_generation_id": stats.get("active_generation_id"),
            })
        return out


# Request models live at module level: FastAPI resolves parameter
# annotations through get_type_hints in module scope, so models defined
# inside create_app are invisible to it.
try:
    from pydantic import BaseModel, Field
except ImportError:  # pragma: no cover - extra not installed
    BaseModel = object  # type: ignore[assignment]

    def Field(*_a, **_k):  # type: ignore[misc]
        raise ImportError("install mctx[server] for the HTTP API")


class CreateArtifact(BaseModel):  # type: ignore[misc]
    path: str = Field(..., description="artifact file path to create")
    workspace: str = Field("default", min_length=1)


class RegisterArtifact(BaseModel):  # type: ignore[misc]
    path: str


class IndexRequest(BaseModel):  # type: ignore[misc]
    roots: list[str] = Field(default_factory=list,
                             description="source root directories;"
                                         " defaults to stored roots")


class RetrieveRequest(BaseModel):  # type: ignore[misc]
    query: str = Field(..., min_length=1)
    task_type: str = "general"
    token_budget: int = Field(6000, ge=50, le=2_000_000)
    detail_level: str = "evidence"
    max_graph_hops: int = Field(1, ge=0, le=4)
    visibilities: list[str] | None = None


class ExpandRequest(BaseModel):  # type: ignore[misc]
    handle: str
    additional_budget: int = Field(2000, ge=50, le=1_000_000)


class VerifyRequest(BaseModel):  # type: ignore[misc]
    deep: bool = False


def create_app(*, allow_index: bool = True) -> "Any":
    """Build the FastAPI application. ``allow_index=False`` serves a
    read-only retrieval API (no compile/refresh endpoints)."""
    from fastapi import FastAPI, HTTPException, Request

    app = FastAPI(
        title="MCTX Context Intelligence API",
        version="1.0.0",
        description="Source-traceable context compilation and"
                    " token-budgeted evidence retrieval (MAKOS).",
    )
    registry = ArtifactRegistry()

    def _error(exc: Exception) -> HTTPException:
        if isinstance(exc, MCTXError):
            payload = exc.to_dict()
            status = _STATUS_BY_CODE.get(exc.code, 400)
        else:
            payload = {"code": "MCTX_INTERNAL_ERROR", "message": str(exc),
                       "retryable": False}
            status = 500
        return HTTPException(status_code=status, detail={"error": payload})

    @app.middleware("http")
    async def mctx_error_middleware(request: Request, call_next):
        try:
            return await call_next(request)
        except HTTPException:
            raise
        except MCTXError as exc:
            raise _error(exc) from exc

    # ---- artifact lifecycle --------------------------------------------------

    @app.post("/v1/artifacts", status_code=201)
    def create_artifact(body: CreateArtifact):
        try:
            if Path(body.path).exists():
                raise InvalidArtifactError(
                    f"file already exists: {body.path}")
            with registry.register_create(body.path, body.workspace) as client:
                artifact_id = client.open(readonly=True).artifact_id
            return {"artifact_id": artifact_id,
                    "path": body.path, "workspace": body.workspace}
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.post("/v1/artifacts/register")
    def register_artifact(body: RegisterArtifact):
        try:
            with registry.register(body.path) as client:
                artifact_id = client.open(readonly=True).artifact_id
            return {"artifact_id": artifact_id,
                    "path": body.path}
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.get("/v1/artifacts")
    def list_artifacts():
        return {"artifacts": registry.list()}

    @app.get("/v1/artifacts/{artifact_id}/stats")
    def stats(artifact_id: str):
        try:
            with registry.get(artifact_id) as client:
                return client.stats()
        except MCTXError as exc:
            raise _error(exc) from exc

    # ---- ingestion (optionally disabled) ---------------------------------------

    def _index_guard() -> None:
        if not allow_index:
            raise HTTPException(
                status_code=403,
                detail={"error": {
                    "code": "MCTX_POLICY_BLOCKED",
                    "message": "this server is read-only (allow_index=False)",
                    "retryable": False}})

    @app.post("/v1/artifacts/{artifact_id}/index")
    def index_artifact(artifact_id: str, body: IndexRequest):
        _index_guard()
        try:
            with registry.lock(artifact_id):
                with registry.get(artifact_id) as client:
                    report = client.compile(
                        [Path(r) for r in body.roots] if body.roots else None)
            return report.to_dict()
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.post("/v1/artifacts/{artifact_id}/refresh")
    def refresh_artifact(artifact_id: str, body: IndexRequest):
        _index_guard()
        try:
            with registry.lock(artifact_id):
                with registry.get(artifact_id) as client:
                    report = client.refresh(
                        [Path(r) for r in body.roots] if body.roots else None)
            return report.to_dict()
        except MCTXError as exc:
            raise _error(exc) from exc

    # ---- retrieval ---------------------------------------------------------------

    @app.post("/v1/artifacts/{artifact_id}/retrieve")
    def retrieve(artifact_id: str, body: RetrieveRequest):
        try:
            with registry.get(artifact_id) as client:
                result = client.retrieve(
                    body.query,
                    task_type=body.task_type,
                    token_budget=body.token_budget,
                    detail_level=body.detail_level,
                    max_graph_hops=body.max_graph_hops,
                    visibilities=tuple(body.visibilities)
                    if body.visibilities else None,
                )
            return result.to_dict()
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.post("/v1/artifacts/{artifact_id}/expand")
    def expand(artifact_id: str, body: ExpandRequest):
        try:
            with registry.get(artifact_id) as client:
                result = client.expand(body.handle, body.additional_budget)
            return result.to_dict()
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.get("/v1/artifacts/{artifact_id}/sources")
    def sources(artifact_id: str, limit: int = 50, offset: int = 0):
        try:
            with registry.get(artifact_id) as client:
                art = client.open(readonly=True)
                rows = art._conn.execute(
                    "SELECT s.source_id, s.logical_uri, s.display_name,"
                    " s.source_kind, s.visibility_label, s.updated_at"
                    " FROM sources s WHERE s.deleted_at IS NULL"
                    " ORDER BY s.logical_uri LIMIT ? OFFSET ?",
                    (limit, offset)).fetchall()
                total = art._conn.execute(
                    "SELECT count(*) FROM sources WHERE deleted_at IS NULL"
                ).fetchone()[0]
            return {"total": total, "sources": [dict(r) for r in rows]}
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.get("/v1/artifacts/{artifact_id}/chunks/{chunk_id}")
    def chunk(artifact_id: str, chunk_id: str):
        try:
            with registry.get(artifact_id) as client:
                art = client.open(readonly=True)
                row = art._conn.execute(
                    "SELECT c.chunk_id, c.chunk_kind, c.text_content,"
                    " c.locator_json, c.content_sha256, s.logical_uri"
                    " FROM chunks c"
                    " JOIN source_revisions sr ON"
                    "  sr.source_revision_id = c.source_revision_id"
                    " JOIN sources s ON s.source_id = sr.source_id"
                    " WHERE c.chunk_id = ?", (chunk_id,)).fetchone()
            if not row:
                raise InvalidArtifactError(f"chunk not found: {chunk_id}")
            import json as _json
            return {"chunk_id": row["chunk_id"], "kind": row["chunk_kind"],
                    "content": row["text_content"],
                    "locator": _json.loads(row["locator_json"]),
                    "content_sha256": row["content_sha256"],
                    "source": row["logical_uri"]}
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.post("/v1/artifacts/{artifact_id}/verify")
    def verify(artifact_id: str, body: VerifyRequest):
        try:
            client = registry.get(artifact_id)
            return verify_artifact(client.path, deep=body.deep)
        except MCTXError as exc:
            raise _error(exc) from exc

    @app.get("/v1/health")
    def health():
        return {"ok": True, "artifacts": len(registry.list()),
                "visibilities_supported": list(ALL_VISIBILITIES)}

    return app


def main(argv: list[str] | None = None) -> int:  # CLI entry (serve-http)
    import argparse

    parser = argparse.ArgumentParser(
        prog="mctx serve-http", description="MCTX HTTP API server")
    parser.add_argument("artifacts", nargs="*",
                        help="artifact files (or directory) to register"
                             " at startup")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--read-only", action="store_true",
                        help="disable index/refresh endpoints")
    args = parser.parse_args(argv)

    import uvicorn

    app = create_app(allow_index=not args.read_only)

    @app.on_event("startup")
    def _register_initial() -> None:
        from fastapi.testclient import TestClient  # noqa: F401 (docs only)
        for target in args.artifacts:
            path = Path(target)
            if path.is_dir():
                candidates = sorted(path.glob("*.mctx"))
            else:
                candidates = [path]
            for artifact_path in candidates:
                try:
                    registry.register(str(artifact_path))
                    print(f"registered: {artifact_path}")
                except MCTXError as exc:
                    print(f"skip {artifact_path}: {exc.message}")

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
