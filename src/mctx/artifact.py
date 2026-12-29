""".mctx artifact: create, open (with the spec's reader algorithm), meta
access, transaction helpers and backup.

Physical form: a standard SQLite database file (ADR-001). Identification:
``application_id = 1296258136`` (ASCII 'MCTX'), ``user_version = 10000``
(schema 1.0.0), plus a complete ``mctx_meta`` catalogue (FORMAT_SPEC 13.4).

Concurrency model (FORMAT_SPEC 13.9): concurrent readers + one coordinated
writer. All compiler writes happen inside a single ``BEGIN IMMEDIATE``
transaction that ends by flipping ``active_generation_id``; readers therefore
observe either the previous or the next complete generation, never a mix
(atomic generations, invariant I-07). WAL journal mode is enabled for local
files because it gives readers non-blocking snapshot reads; the spec's
warning about network filesystems applies - do not put a WAL artifact on
NFS/SMB storage.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from . import ids, schema
from .errors import InvalidArtifactError, UnsupportedFormatVersionError

COMPILER_NAME = "mctx-reference-compiler"
COMPILER_VERSION = "0.1.0"


def utc_now() -> str:
    """RFC 3339 UTC timestamp with second precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Artifact:
    """Open handle to a .mctx file. Use :func:`create` or :func:`open`."""

    def __init__(self, conn: sqlite3.Connection, path: Path, readonly: bool):
        self._conn = conn
        self.path = path
        self.readonly = readonly
        self._closed = False

    # -- lifecycle -----------------------------------------------------------

    @staticmethod
    def create(path: str | os.PathLike[str], workspace_name: str) -> "Artifact":
        """Create a new empty artifact with one workspace row.

        Raises if the file already exists - creation is explicit.
        """
        p = Path(path)
        if p.exists():
            raise InvalidArtifactError(f"file already exists: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(schema.DDL)
            conn.execute(f"PRAGMA application_id={schema.APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version={schema.SCHEMA_VERSION_1_0_0}")

            artifact_id = ids.random_artifact_id()
            ws_id = ids.workspace_id(workspace_name)
            now = utc_now()
            meta: dict[str, Any] = {
                "format_name": schema.FORMAT_NAME,
                "format_version": schema.FORMAT_VERSION,
                "minimum_reader_version": schema.MINIMUM_READER_VERSION,
                "application_id": schema.APPLICATION_ID,
                "artifact_id": artifact_id,
                "artifact_mode": "workspace-index",
                "workspace_id": ws_id,
                "workspace_name": workspace_name,
                "created_at": now,
                "updated_at": now,
                "compiler_name": COMPILER_NAME,
                "compiler_version": COMPILER_VERSION,
                "source_count": 0,
                "revision_count": 0,
                "unit_count": 0,
                "chunk_count": 0,
                "active_generation_id": None,
                "feature_flags": {"fts5": True, "embeddings": False, "portable_blobs": False},
                "privacy_profile": "local-default",
                "schema_fingerprint": schema.table_fingerprint(conn),
                "handle_secret": secrets.token_hex(32),
                "generation_sequence": 0,
            }
            with transaction(conn):
                conn.executemany(
                    "INSERT INTO mctx_meta(key, value_json) VALUES(?, ?)",
                    [(k, json.dumps(v)) for k, v in meta.items()],
                )
                conn.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at)"
                    " VALUES(?, ?, ?)",
                    (schema.SCHEMA_VERSION_1_0_0, "initial schema", now),
                )
                conn.execute(
                    "INSERT INTO workspaces(workspace_id, name, created_at, updated_at)"
                    " VALUES(?, ?, ?, ?)",
                    (ws_id, workspace_name, now, now),
                )
                conn.execute(
                    "INSERT INTO audit_events(event_id, occurred_at, actor, action, subject,"
                    " details_json) VALUES(?, ?, ?, ?, ?, ?)",
                    (
                        f"evt_{secrets.token_hex(12)}",
                        now,
                        "local",
                        "artifact.create",
                        artifact_id,
                        json.dumps({"workspace": workspace_name}),
                    ),
                )
        except Exception:
            conn.close()
            raise
        return Artifact(conn, p, readonly=False)

    @staticmethod
    def open(
        path: str | os.PathLike[str], *, readonly: bool | None = None
    ) -> "Artifact":
        """Open an existing artifact using the spec's reader algorithm.

        1. open read-only unless a write was explicitly requested;
        2. verify SQLite header and application_id;
        3. read user_version / format_version;
        4. reject incompatible major versions with a specific error;
        5. verify required tables;
        6. never migrate during read-only open.
        """
        p = Path(path)
        if not p.exists():
            raise InvalidArtifactError(f"no such artifact: {p}")
        if readonly is None:
            readonly = not os.access(p, os.W_OK)
        uri = f"file:{p.as_posix()}?mode={'ro' if readonly else 'rw'}"
        try:
            conn = sqlite3.connect(uri, uri=True, isolation_level=None)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            raise InvalidArtifactError(f"cannot open artifact: {exc}") from exc
        try:
            Artifact._verify_header(conn, p)
            Artifact._verify_schema(conn)
            if not readonly:
                conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            conn.close()
            raise
        return Artifact(conn, p, readonly=readonly)

    @staticmethod
    def _verify_header(conn: sqlite3.Connection, p: Path) -> None:
        try:
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise InvalidArtifactError(
                f"not a SQLite database: {p}", details={"reason": str(exc)}
            ) from exc
        if app_id != schema.APPLICATION_ID:
            raise InvalidArtifactError(
                f"not a MCTX artifact (application_id={app_id}, "
                f"expected {schema.APPLICATION_ID}): {p}"
            )
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        major = schema.decode_user_version(user_version)[0]
        supported_majors = {
            schema.decode_user_version(v)[0] for v in schema.SUPPORTED_SCHEMA_VERSIONS
        }
        if major not in supported_majors:
            raise UnsupportedFormatVersionError(
                f"artifact schema version {user_version} is not supported by this "
                f"reader (supported: {list(schema.SUPPORTED_SCHEMA_VERSIONS)})",
                details={"user_version": user_version},
            )

    @staticmethod
    def _verify_schema(conn: sqlite3.Connection) -> None:
        present = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
        }
        missing = [t for t in schema.REQUIRED_TABLES if t not in present]
        if missing:
            raise InvalidArtifactError(
                "artifact is missing required tables",
                details={"missing": missing},
            )
        try:
            conn.execute("SELECT count(*) FROM fts_chunks").fetchone()
        except sqlite3.DatabaseError as exc:
            raise InvalidArtifactError(
                f"FTS5 index unusable: {exc}",
                details={"hint": "this SQLite build may lack FTS5"},
            ) from exc

    # -- meta ----------------------------------------------------------------

    def meta(self) -> dict[str, Any]:
        rows = self._conn.execute("SELECT key, value_json FROM mctx_meta").fetchall()
        return {k: json.loads(v) for k, v in rows}

    def meta_get(self, key: str, default: Any = None) -> Any:
        row = self._conn.execute(
            "SELECT value_json FROM mctx_meta WHERE key=?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row else default

    def meta_set(self, key: str, value: Any) -> None:
        if self.readonly:
            raise InvalidArtifactError("artifact opened read-only")
        self._conn.execute(
            "INSERT INTO mctx_meta(key, value_json) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
            (key, json.dumps(value)),
        )

    @property
    def artifact_id(self) -> str:
        return self.meta_get("artifact_id")

    @property
    def active_generation_id(self) -> str | None:
        return self.meta_get("active_generation_id")

    def audit(self, action: str, subject: str | None = None,
              details: dict[str, Any] | None = None, actor: str = "local") -> None:
        """Append an audit event. Never stores raw content (NFR-OBS-001)."""
        self._conn.execute(
            "INSERT INTO audit_events(event_id, occurred_at, actor, action, subject,"
            " details_json) VALUES(?, ?, ?, ?, ?, ?)",
            (
                f"evt_{secrets.token_hex(12)}",
                utc_now(),
                actor,
                action,
                subject,
                json.dumps(details or {}, sort_keys=True),
            ),
        )

    # -- transactions ---------------------------------------------------------

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Single-writer transaction. Use for every compile/refresh commit."""
        if self.readonly:
            raise InvalidArtifactError("artifact opened read-only")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def close(self) -> None:
        if not self._closed:
            self._conn.close()
            self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> "Artifact":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- backup ---------------------------------------------------------------

    def backup_to(self, destination: str | os.PathLike[str]) -> Path:
        """Consistent hot backup via the SQLite backup API."""
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(str(dest))
        try:
            with target:
                self._conn.backup(target)
        finally:
            target.close()
        return dest

    # -- convenience queries ---------------------------------------------------

    def stats(self) -> dict[str, Any]:
        m = self.meta()
        conn = self._conn
        counts: dict[str, int] = {}
        for table in ("sources", "source_revisions", "units", "chunks", "symbols",
                      "edges", "facts", "index_generations"):
            counts[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        gen_rows = conn.execute(
            "SELECT status, count(*) FROM index_generations GROUP BY status"
        ).fetchall()
        return {
            "artifact_id": m.get("artifact_id"),
            "workspace": m.get("workspace_name"),
            "format_version": m.get("format_version"),
            "artifact_mode": m.get("artifact_mode"),
            "active_generation_id": m.get("active_generation_id"),
            "created_at": m.get("created_at"),
            "updated_at": m.get("updated_at"),
            "counts": counts,
            "generations": {status: n for status, n in gen_rows},
            "file_size_bytes": os.path.getsize(self.path),
        }


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Plain transaction used during artifact creation."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
