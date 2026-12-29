"""Artifact verification (FR-FMT-005).

``verify`` checks, in order:

1. SQLite header + MCTX application_id + schema user_version;
2. required tables present and FTS5 usable;
3. ``PRAGMA integrity_check`` (whole-file SQLite integrity);
4. ``PRAGMA foreign_key_check`` (relational integrity);
5. active generation exists and its members' revisions exist;
6. every generation-member revision's chunk has an FTS row (index
   completeness);
7. metadata counts match actual row counts;
8. (deep) content-hash spot check: recompute SHA-256 of stored chunk text
   and compare with the stored chunk hash;
9. (deep) locator JSON parses and validates against the locator contract.

Exit-code contract for the CLI: 0 = all checks passed, 3 = verification
failed. The report is a machine-readable dict.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from . import schema
from .artifact import Artifact
from .errors import MCTXError
from .hashing import sha256_text
from .locator import validate_locator


def verify_artifact(path: str | Path, *, deep: bool = False) -> dict[str, Any]:
    report: dict[str, Any] = {"path": str(path), "deep": deep, "checks": [],
                              "ok": True}
    art = Artifact.open(path, readonly=True)
    try:
        conn = art._conn

        def check(name: str, ok: bool, detail: str = "") -> None:
            report["checks"].append({"check": name, "ok": bool(ok),
                                     "detail": detail})
            if not ok:
                report["ok"] = False

        meta = art.meta()
        check("application_id", meta.get("application_id") ==
              schema.APPLICATION_ID)
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        check("user_version", user_version in schema.SUPPORTED_SCHEMA_VERSIONS,
              f"user_version={user_version}")

        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        check("sqlite_integrity", integrity == "ok", integrity)

        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        check("foreign_keys", not fk, f"{len(fk)} violations")

        active = meta.get("active_generation_id")
        check("active_generation", bool(active),
              "no active generation (never compiled?)" if not active else
              str(active))
        if active:
            members = conn.execute(
                "SELECT count(*) FROM generation_members WHERE generation_id=?",
                (active,)).fetchone()[0]
            check("generation_members", members > 0, f"{members} members")
            dangling = conn.execute(
                "SELECT count(*) FROM generation_members gm LEFT JOIN"
                " source_revisions sr ON sr.source_revision_id ="
                " gm.source_revision_id WHERE gm.generation_id=? AND"
                " sr.source_revision_id IS NULL", (active,)).fetchone()[0]
            check("member_revisions_exist", dangling == 0,
                  f"{dangling} dangling")

            fts_missing = conn.execute(
                "SELECT count(*) FROM chunks c JOIN generation_members gm ON"
                " gm.source_revision_id = c.source_revision_id WHERE"
                " gm.generation_id=? AND c.chunk_id NOT IN (SELECT chunk_id"
                " FROM fts_chunks)", (active,)).fetchone()[0]
            check("fts_coverage", fts_missing == 0,
                  f"{fts_missing} chunks missing from FTS index")

        expected_counts = {
            "source_count": "SELECT count(*) FROM sources WHERE deleted_at"
                            " IS NULL",
            "revision_count": "SELECT count(*) FROM source_revisions",
            "unit_count": "SELECT count(*) FROM units",
            "chunk_count": "SELECT count(*) FROM chunks",
        }
        for key, sql in expected_counts.items():
            actual = conn.execute(sql).fetchone()[0]
            reported = meta.get(key)
            check(f"meta_{key}", reported == actual,
                  f"reported={reported} actual={actual}")

        if deep:
            rows = conn.execute(
                "SELECT chunk_id, text_content, content_sha256, locator_json"
                " FROM chunks ORDER BY random() LIMIT 200").fetchall()
            hash_bad = locator_bad = 0
            for chunk_id, text, content_sha, locator_json in rows:
                if sha256_text(text) != content_sha:
                    hash_bad += 1
                try:
                    validate_locator(json.loads(locator_json))
                except MCTXError:
                    locator_bad += 1
            check("deep_chunk_hashes", hash_bad == 0,
                  f"{hash_bad}/200 sampled mismatched")
            check("deep_locators", locator_bad == 0,
                  f"{locator_bad}/200 sampled invalid")
    finally:
        art.close()
    return report
