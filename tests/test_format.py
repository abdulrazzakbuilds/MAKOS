"""Format-layer tests: identification, reader algorithm, verification."""

from __future__ import annotations

import sqlite3

import pytest

from mctx.artifact import Artifact
from mctx.errors import InvalidArtifactError, UnsupportedFormatVersionError
from mctx.schema import APPLICATION_ID


def test_create_sets_identification(tmp_path):
    art = Artifact.create(tmp_path / "x.mctx", "w")
    conn = art._conn
    assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 10000
    meta = art.meta()
    assert meta["format_name"] == "MCTX"
    assert meta["format_version"] == "1.0.0"
    assert meta["application_id"] == 1296258136
    assert meta["artifact_mode"] == "workspace-index"
    for key in ("minimum_reader_version", "artifact_id", "workspace_id",
                "created_at", "updated_at", "compiler_name",
                "compiler_version", "source_count", "revision_count",
                "unit_count", "active_generation_id", "feature_flags",
                "privacy_profile"):
        assert key in meta, f"missing required metadata key {key}"
    art.close()


def test_create_refuses_existing_file(tmp_path):
    p = tmp_path / "x.mctx"
    Artifact.create(p, "w").close()
    with pytest.raises(InvalidArtifactError):
        Artifact.create(p, "w")


def test_open_rejects_non_sqlite(tmp_path):
    p = tmp_path / "not-db.mctx"
    p.write_bytes(b"definitely not a sqlite file" * 10)
    with pytest.raises(InvalidArtifactError):
        Artifact.open(p)


def test_open_rejects_foreign_sqlite(tmp_path):
    p = tmp_path / "foreign.mctx"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE t(x)")
    conn.commit()
    conn.close()
    with pytest.raises(InvalidArtifactError):
        Artifact.open(p)


def test_open_rejects_wrong_app_id(tmp_path):
    p = tmp_path / "wrong-id.mctx"
    art = Artifact.create(p, "w")
    art._conn.execute("PRAGMA application_id=12345")
    art.close()
    with pytest.raises(InvalidArtifactError):
        Artifact.open(p)


def test_open_rejects_unsupported_schema_version(tmp_path):
    p = tmp_path / "future.mctx"
    art = Artifact.create(p, "w")
    art._conn.execute("PRAGMA user_version=99999")  # future major
    art.close()
    with pytest.raises(UnsupportedFormatVersionError):
        Artifact.open(p)


def test_readonly_open_does_not_migrate(tmp_path, tiny_ws):
    p = tmp_path / "x.mctx"
    art = Artifact.create(p, "w")
    from mctx.compiler import Compiler
    Compiler(art).compile([tiny_ws])
    art.close()
    art2 = Artifact.open(p, readonly=True)
    assert art2.readonly
    assert art2.active_generation_id is not None
    with pytest.raises(InvalidArtifactError):
        with art2.write_transaction():
            pass
    art2.close()


def test_wal_artifact_reopens_after_unclean_close(tmp_path, tiny_ws):
    """Simulate a crash: no .close(); the artifact must still open and the
    last committed generation must be intact (WAL recovery)."""
    import os

    p = tmp_path / "crash.mctx"
    art = Artifact.create(p, "w")
    from mctx.compiler import Compiler
    report = Compiler(art).compile([tiny_ws])
    gen = report.generation_id
    # deliberately leak the connection (no close) - os._exit simulation
    del art
    art2 = Artifact.open(p)
    assert art2.active_generation_id == gen
    art2.close()


def test_backup_roundtrip(tmp_path, tiny_ws):
    p = tmp_path / "x.mctx"
    art = Artifact.create(p, "w")
    from mctx.compiler import Compiler
    Compiler(art).compile([tiny_ws])
    backup = art.backup_to(tmp_path / "backup.mctx")
    art.close()
    restored = Artifact.open(backup)
    assert restored.active_generation_id is not None
    restored.close()
