"""Compiler correctness: idempotency, incremental updates, atomicity,
tombstones and honest per-source reporting."""

from __future__ import annotations

import sqlite3

import pytest

from mctx.compiler import Compiler
from mctx.errors import MCTXError
from mctx.sdk import MCTXClient


def test_idempotent_recompile_no_new_generation(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    r1 = client.compile([tiny_ws])
    assert r1.created_generation
    r2 = client.compile([tiny_ws])
    assert not r2.created_generation
    assert r2.generation_id == r1.generation_id
    assert r2.counts().get("unchanged") == r1.counts().get("indexed")
    stats = client.stats()
    assert stats["counts"]["source_revisions"] == 2  # one per source
    client.close()


def test_changed_file_creates_new_revision_and_generation(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    r1 = client.compile([tiny_ws])
    (tiny_ws / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
    r2 = client.compile([tiny_ws])
    assert r2.created_generation
    assert r2.generation_id != r1.generation_id
    counts = r2.counts()
    assert counts.get("unchanged", 0) >= 1  # notes.md unchanged
    assert counts.get("indexed", 0) == 1    # calc.py re-extracted
    stats = client.stats()
    # 2 revisions for calc.py (old retained) + 1 for notes.md
    assert stats["counts"]["source_revisions"] == 3
    # old generation still queryable (retired, not deleted)
    art = client.open(readonly=True)
    gens = art._conn.execute(
        "SELECT status FROM index_generations").fetchall()
    assert {g[0] for g in gens} == {"active", "retired"}
    art.close()
    client.close()


def test_atomicity_failure_leaves_previous_generation(tiny_ws, tmp_path,
                                                      monkeypatch):
    """Inject a failure after persistence but before commit: the active
    generation must remain the previous one and no staging rows survive."""
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    r1 = client.compile([tiny_ws])
    gen1 = r1.generation_id

    (tiny_ws / "src" / "calc.py").write_text("def new():\n    return 1\n")

    compiler = Compiler(client.open())

    def boom(conn, gen_id, members):
        raise RuntimeError("simulated crash before commit")

    monkeypatch.setattr(compiler, "_validate_generation", boom)
    with pytest.raises(RuntimeError):
        compiler.compile([tiny_ws])

    art = client.open(readonly=True)
    assert art.active_generation_id == gen1  # unchanged
    # no staging generation rows leaked
    staging = art._conn.execute(
        "SELECT count(*) FROM index_generations WHERE status='staging'"
    ).fetchone()[0]
    assert staging == 0
    art.close()
    client.close()


def test_deleted_source_tombstoned(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    client.compile([tiny_ws])
    (tiny_ws / "notes.md").unlink()
    r2 = client.compile([tiny_ws])
    assert r2.created_generation
    art = client.open(readonly=True)
    row = art._conn.execute(
        "SELECT deleted_at FROM sources s WHERE s.logical_uri LIKE"
        " '%notes.md'").fetchone()
    assert row and row[0] is not None
    # deleted source is not a member of the new generation
    member = art._conn.execute(
        "SELECT count(*) FROM generation_members gm JOIN sources s ON"
        " s.source_id = gm.source_id WHERE s.logical_uri LIKE '%notes.md'"
        " AND gm.generation_id = ?", (r2.generation_id,)).fetchone()[0]
    assert member == 0
    # and it no longer matches retrieval
    result = client.retrieve("Some intro text", token_budget=2000)
    paths = [i["path"] for i in result.items]
    assert not any("notes.md" in p for p in paths)
    art.close()
    client.close()


def test_failed_source_reported_not_silently_skipped(tmp_path):
    ws = tmp_path / "bad"
    ws.mkdir()
    (ws / "good.txt").write_text("fine text\n")
    (ws / "weird.xyzunknown").write_text("opaque bytes")
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    statuses = {r.path.split("/")[-1]: r.status for r in report.results}
    assert statuses["good.txt"] == "indexed"
    assert statuses["weird.xyzunknown"] == "unsupported"
    client.close()


def test_generation_counts_match_meta(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    client.compile([tiny_ws])
    art = client.open(readonly=True)
    meta = art.meta()
    conn = art._conn
    assert meta["source_count"] == conn.execute(
        "SELECT count(*) FROM sources WHERE deleted_at IS NULL").fetchone()[0]
    assert meta["unit_count"] == conn.execute(
        "SELECT count(*) FROM units").fetchone()[0]
    assert meta["chunk_count"] == conn.execute(
        "SELECT count(*) FROM chunks").fetchone()[0]
    art.close()
    client.close()


def test_prune_removes_old_revisions(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "t.mctx")
    client.create_workspace("w")
    client.compile([tiny_ws])
    (tiny_ws / "src" / "calc.py").write_text("def x():\n    return 1\n")
    client.compile([tiny_ws])
    (tiny_ws / "src" / "calc.py").write_text("def y():\n    return 2\n")
    client.compile([tiny_ws])
    art = client.open()
    before = art.stats()["counts"]
    result = Compiler(art).prune(keep_generations=1)
    after = art.stats()["counts"]
    assert result["generations_dropped"] >= 1
    assert after["source_revisions"] < before["source_revisions"]
    assert after["chunks"] < before["chunks"]
    # FTS rows pruned in lockstep
    fts = art._conn.execute("SELECT count(*) FROM fts_chunks").fetchone()[0]
    assert fts == after["chunks"]
    art.close()
    client.close()
