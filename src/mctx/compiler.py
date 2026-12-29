"""The MCTX compiler: ingestion pipeline with atomic index generations.

Implements the pipeline stages of the system architecture (section 16):

    DISCOVER -> POLICY_CHECK -> DETECT -> FINGERPRINT -> EXTRACT ->
    NORMALIZE -> PERSIST -> VALIDATE -> COMMIT

Correctness properties (each verified by tests):

* **Atomic generations (I-07):** every compile runs inside ONE ``BEGIN
  IMMEDIATE`` transaction whose last write flips ``active_generation_id``.
  A crash or exception rolls back everything; readers never observe a
  half-built index.
* **Idempotency (NFR-REL-003):** unchanged content + extractor + config
  yields identical deterministic IDs, so re-compilation reuses revisions
  and chunks; a no-change run does not even create a new generation.
* **Immutability (ADR-005):** changed sources create NEW revision rows;
  old revisions stay queryable by pinned old generations until pruned.
* **Honest reporting (FR-SRC-006):** indexed / unchanged / blocked /
  unsupported / failed are reported separately; nothing is silently
  treated as indexed.

Source deleted from disk: tombstoned (``sources.deleted_at`` set, excluded
from the new generation) with an audit event - old generations still see
their own revision of it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import ids, schema
from .artifact import Artifact, utc_now
from .errors import ExtractorError
from .extractors import ExtractOptions, select_extractor
from .extractors.common import rel_path as _rel_of_uri
from .extractors.gitmeta import collect_git_metadata
from .hashing import sha256_bytes, sha256_hex_digest_of_parts
from .ignore import IgnoreRules, iter_workspace_files
from .ir import ExtractionBundle, SourceDescriptor
from .security import SecurityPolicy

SOURCE_KINDS = {
    ".txt": "text", ".log": "text", ".rst": "text",
    ".md": "documentation", ".markdown": "documentation",
    ".json": "data", ".yaml": "config", ".yml": "config", ".toml": "config",
    ".csv": "data", ".tsv": "data",
    ".py": "code", ".pyi": "code",
    ".ts": "code", ".tsx": "code", ".js": "code", ".jsx": "code",
    ".mjs": "code", ".cjs": "code",
}


@dataclass
class SourceResult:
    path: str
    status: str  # indexed | unchanged | blocked | unsupported | failed
    reason: str | None = None
    source_id: str | None = None
    revision_id: str | None = None
    warnings: int = 0


@dataclass
class CompileReport:
    generation_id: str | None = None
    created_generation: bool = False
    results: list[SourceResult] = field(default_factory=list)
    git: dict | None = None

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.results:
            out[r.status] = out.get(r.status, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_id": self.generation_id,
            "created_generation": self.created_generation,
            "counts": self.counts(),
            "git": self.git,
            "results": [
                {
                    "path": r.path, "status": r.status, "reason": r.reason,
                    "source_id": r.source_id, "revision_id": r.revision_id,
                    "warnings": r.warnings,
                }
                for r in self.results
            ],
        }


_COMPOUND_SPLIT_RE = re.compile(r"[_\-.:]+")


def _fts_searchable(text: str) -> str:
    """FTS text with a compound-split shadow copy appended.

    FTS5's unicode61 tokenizer treats ``key_rotation_days`` as a single
    token, so the query term ``rotation`` can never match it - a classic
    code/config search failure found on the reference benchmark (the
    app.yaml evidence was unreachable for a query about "rotation").
    Appending a copy with compound separators turned into spaces lets BM25
    match the individual words, while the exact original text stays indexed
    first so exact-phrase matching is unchanged. The relational
    ``chunks.text_content`` always keeps the exact evidence text.
    """
    if not text:
        return text
    return text + "\n" + _COMPOUND_SPLIT_RE.sub(" ", text)


class Compiler:
    def __init__(self, artifact: Artifact):
        self.artifact = artifact
        if artifact.readonly:
            raise ExtractorError("compiler requires a writable artifact")

    # -- public API -------------------------------------------------------------

    def compile(
        self,
        roots: list[str | Path],
        *,
        policy: SecurityPolicy | None = None,
        extra_ignore: list[str] | None = None,
        options: ExtractOptions | None = None,
        actor: str = "local",
    ) -> CompileReport:
        policy = policy or SecurityPolicy()
        options = options or ExtractOptions()
        roots = [Path(r).resolve() for r in roots]
        for root in roots:
            if not root.is_dir():
                raise ExtractorError(f"root is not a directory: {root}")

        report = CompileReport()
        conn = self.artifact._conn
        workspace_id = self.artifact.meta_get("workspace_id")

        # ---- Stage A: discovery (per root, with ignore rules) ----------------
        root_names = {r.name: r for r in roots}
        if len(root_names) != len(roots):
            raise ExtractorError("root directory names must be unique")

        discovered: dict[str, Path] = {}  # rel under root name -> abs path
        for root in roots:
            rules = IgnoreRules.load(root)
            if extra_ignore:
                for pattern in extra_ignore:
                    rules.add(pattern)
            included, _ignored = iter_workspace_files(root, rules)
            for rel in included:
                key = f"{root.name}/{rel}"
                discovered[key] = root / rel

        # ---- reconcile with existing sources (tombstone deletions) -----------
        existing = {
            row[0]: (row[1], row[2])
            for row in conn.execute(
                "SELECT logical_uri, source_id, current_revision_id FROM sources"
                " WHERE deleted_at IS NULL"
            )
        }
        prefix = f"workspace://{workspace_id}/"
        known_keys = {
            uri[len(prefix):]: (sid, rev) for uri, (sid, rev) in existing.items()
            if uri.startswith(prefix)
        }
        deleted_keys = [k for k in known_keys if k not in discovered]

        # ---- stages B-F per source -------------------------------------------
        bundles: list[ExtractionBundle] = []
        reuse: dict[str, tuple[str, str]] = {}  # key -> (source_id, rev_id)
        blocked_findings: list[dict] = []

        for key in sorted(discovered):
            abs_path = discovered[key]
            rel_in_root = key.split("/", 1)[1]
            root_name = key.split("/", 1)[0]

            # Stage B: security gate - path level (against ITS root)
            gate = policy.check_path(abs_path, root_names[root_name])
            if not gate.allowed:
                report.results.append(SourceResult(
                    key, "blocked", gate.reason))
                continue
            try:
                data = abs_path.read_bytes()
            except OSError as exc:
                report.results.append(SourceResult(key, "failed", str(exc)))
                continue
            # Stage B: content-level secret scan
            findings = policy.scan_bytes(data)
            if policy.block_secret_files and any(
                f["blocking"] for f in findings
            ):
                report.results.append(SourceResult(
                    key, "blocked",
                    "secret material detected: "
                    + ",".join(sorted({f["pattern"] for f in findings
                                       if f["blocking"]})),
                ))
                blocked_findings.append({"path": key,
                                         "patterns": [f["pattern"] for f in findings]})
                continue

            sha = sha256_bytes(data)
            ext = abs_path.suffix.lower()

            # Stage C: fingerprint - can we reuse the committed revision?
            prior = known_keys.get(key)
            if prior is not None:
                sid, rev = prior
                row = conn.execute(
                    "SELECT extractor_id, extractor_version, config_fingerprint"
                    " FROM source_revisions WHERE source_revision_id = ?",
                    (rev,),
                ).fetchone()
                if row:
                    candidate_rev = ids.source_revision_id(
                        sid, sha, row[0], row[1], row[2]
                    )
                    if candidate_rev == rev:
                        reuse[key] = (sid, rev)
                        report.results.append(SourceResult(
                            key, "unchanged", None, source_id=sid,
                            revision_id=rev))
                        continue

            # Stage B/D: type detection (content signature + extension)
            head = data[:8192]
            extractor, probe = select_extractor(head, ext)
            if extractor is None:
                report.results.append(SourceResult(
                    key, "unsupported",
                    f"no extractor (ext={ext or 'none'}, probe={probe.notes})"))
                continue

            source_kind = SOURCE_KINDS.get(ext, "other")
            logical_uri = f"{prefix}{key}"
            sid = ids.source_id(workspace_id, logical_uri)
            rev_id = ids.source_revision_id(
                sid, sha, extractor.extractor_id, extractor.version,
                options.fingerprint(),
            )
            descriptor = SourceDescriptor(
                logical_uri=logical_uri,
                display_name=abs_path.name,
                media_type=(extractor.handles_media_types[0]
                            if extractor.handles_media_types else None),
                sha256=sha,
                size_bytes=len(data),
                source_id=sid,
                source_revision_id=rev_id,
                source_kind=source_kind,
                modified_at=utc_now(),
            )

            # Stage D/E: extract + normalize (exceptions contained per file)
            try:
                bundle = extractor.extract(descriptor, data, options)
            except Exception as exc:  # NFR-MAINT-001: contained failure
                report.results.append(SourceResult(
                    key, "failed", f"{type(exc).__name__}: {exc}",
                    source_id=sid))
                continue
            bundle.validate()  # Stage E: IR validation
            bundles.append(bundle)
            report.results.append(SourceResult(
                key, "indexed", None, source_id=sid, revision_id=rev_id,
                warnings=len(bundle.warnings)))

        # ---- git metadata (optional, informational) ---------------------------
        git_meta = None
        for root in roots:
            git_meta = collect_git_metadata(root)
            if git_meta:
                break

        # ---- membership for the new generation --------------------------------
        members: dict[str, str] = {}  # source_id -> revision_id
        for key, (sid, rev) in reuse.items():
            members[sid] = rev
        for bundle in bundles:
            members[bundle.source.source_id] = bundle.source.source_revision_id

        # nothing to do at all?
        if not members and not deleted_keys and not bundles:
            report.generation_id = self.artifact.active_generation_id
            return report

        # no-change optimization: identical membership -> keep generation
        active = self.artifact.active_generation_id
        if active and not bundles and not deleted_keys:
            current_members = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT source_id, source_revision_id FROM generation_members"
                    " WHERE generation_id = ?", (active,))
            }
            if current_members == members:
                report.generation_id = active
                report.git = git_meta
                return report

        # ---- stages G+H: persist, validate, commit (ONE transaction) ----------
        member_fp = sha256_hex_digest_of_parts(
            *sorted(f"{sid}:{rev}" for sid, rev in members.items())
        )
        sequence = int(self.artifact.meta_get("generation_sequence", 0)) + 1
        gen_id = ids.generation_id(self.artifact.artifact_id, member_fp, sequence)
        now = utc_now()

        with self.artifact.write_transaction() as conn:
            created_units = created_chunks = 0
            for bundle in bundles:
                created_units += self._persist_bundle(conn, bundle, now)
                created_chunks += len(bundle.chunks)
            for key in deleted_keys:
                sid, _rev = known_keys[key]
                conn.execute(
                    "UPDATE sources SET deleted_at = ?, updated_at = ?"
                    " WHERE source_id = ?", (now, now, sid))
                self.artifact.audit("source.tombstone", sid,
                                    {"logical_uri": prefix + key}, actor=actor)

            conn.execute(
                "INSERT INTO index_generations(generation_id, status, created_at,"
                " committed_at, source_count, unit_count, chunk_count,"
                " integrity_report_json) VALUES(?,?,?,?,?,?,?,?)",
                (gen_id, "active", now, now, len(members), 0, 0, "null"),
            )
            # Insert members in LOGICAL-URI order (content-derived), not
            # source_id order: source ids embed the workspace identity hash,
            # and id-ordered member rows make every ORDER-BY-less join through
            # generation_members workspace-name-dependent.
            uri_of = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT source_id, logical_uri FROM sources")
            }
            member_rows = sorted(
                (uri_of[sid], sid, rev) for sid, rev in members.items()
            )
            conn.executemany(
                "INSERT INTO generation_members(generation_id, source_id,"
                " source_revision_id) VALUES(?,?,?)",
                [(gen_id, sid, rev) for _uri, sid, rev in member_rows],
            )

            # Stage H: validation before activation
            integrity = self._validate_generation(conn, gen_id, members)

            if active:
                conn.execute(
                    "UPDATE index_generations SET status='retired'"
                    " WHERE generation_id = ?", (active,))
            conn.execute(
                "UPDATE index_generations SET unit_count=?, chunk_count=?,"
                " integrity_report_json=? WHERE generation_id=?",
                (integrity["unit_count"], integrity["chunk_count"],
                 json.dumps(integrity), gen_id),
            )
            # update current_revision pointers
            for sid, rev in members.items():
                conn.execute(
                    "UPDATE sources SET current_revision_id=?, updated_at=?,"
                    " deleted_at=NULL WHERE source_id=?", (rev, now, sid))
            # un-tombstone sources that reappeared
            meta_updates = {
                "source_count": len(members),
                "revision_count": conn.execute(
                    "SELECT count(*) FROM source_revisions").fetchone()[0],
                "unit_count": integrity["unit_count"],
                "chunk_count": integrity["chunk_count"],
                "active_generation_id": gen_id,
                "updated_at": now,
                "generation_sequence": sequence,
            }
            if git_meta:
                meta_updates["git"] = git_meta
            conn.executemany(
                "INSERT INTO mctx_meta(key, value_json) VALUES(?,?)"
                " ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                [(k, json.dumps(v)) for k, v in meta_updates.items()],
            )
            self.artifact.audit(
                "generation.commit", gen_id,
                {"members": len(members), "new_bundles": len(bundles),
                 "tombstoned": len(deleted_keys),
                 "blocked": len(blocked_findings)},
                actor=actor,
            )

        report.generation_id = gen_id
        report.created_generation = True
        report.git = git_meta
        return report

    # -- persistence ---------------------------------------------------------

    def _persist_bundle(self, conn, bundle: ExtractionBundle, now: str) -> int:
        src = bundle.source
        conn.execute(
            "INSERT OR IGNORE INTO workspaces(workspace_id, name, created_at,"
            " updated_at) VALUES(?, ?, ?, ?)",
            (self.artifact.meta_get("workspace_id"),
             self.artifact.meta_get("workspace_name", "workspace"), now, now),
        )
        conn.execute(
            "INSERT INTO sources(source_id, workspace_id, logical_uri,"
            " display_name, source_kind, media_type, current_revision_id,"
            " visibility_label, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id) DO UPDATE SET updated_at=excluded.updated_at,"
            " deleted_at=NULL, current_revision_id=excluded.current_revision_id",
            (src.source_id, self.artifact.meta_get("workspace_id"),
             src.logical_uri, src.display_name, src.source_kind,
             src.media_type, src.source_revision_id, src.visibility_label,
             now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO source_revisions(source_revision_id,"
            " source_id, content_sha256, size_bytes, modified_at,"
            " connector_revision, extractor_id, extractor_version,"
            " config_fingerprint, status, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,'committed',?)",
            (src.source_revision_id, src.source_id, src.sha256,
             src.size_bytes, src.modified_at, None, bundle.extractor_id,
             bundle.extractor_version, bundle.config_fingerprint, now),
        )
        run_id = ids.run_id(src.source_revision_id, bundle.extractor_id, now)
        conn.execute(
            "INSERT OR IGNORE INTO extraction_runs(run_id, source_revision_id,"
            " extractor_id, extractor_version, status, started_at, finished_at,"
            " warnings_json) VALUES(?,?,?,?,?,?,?,?)",
            (run_id, src.source_revision_id, bundle.extractor_id,
             bundle.extractor_version, bundle.status, now, now,
             json.dumps([w.__dict__ for w in bundle.warnings])),
        )

        unit_titles: dict[str, tuple[str | None, str | None]] = {}
        for unit in bundle.units:
            conn.execute(
                "INSERT OR IGNORE INTO units(unit_id, source_revision_id,"
                " parent_unit_id, unit_kind, title, qualified_name, language,"
                " locator_json, content_sha256, is_derived, trust_class,"
                " attributes_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (unit.unit_id, src.source_revision_id, unit.parent_unit_id,
                 unit.unit_kind, unit.title, unit.qualified_name, unit.language,
                 json.dumps(unit.locator, sort_keys=True), unit.content_sha256,
                 int(unit.is_derived), unit.trust_class,
                 json.dumps(unit.attributes, sort_keys=True)),
            )
            unit_titles[unit.unit_id] = (unit.title, unit.qualified_name)

        for chunk in bundle.chunks:
            cur = conn.execute(
                "INSERT OR IGNORE INTO chunks(chunk_id, unit_id,"
                " source_revision_id, chunk_kind, text_content,"
                " content_sha256, token_estimate, locator_json, ordinal,"
                " created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (chunk.chunk_id, chunk.unit_id, src.source_revision_id,
                 chunk.chunk_kind, chunk.text_content, chunk.content_sha256,
                 chunk.token_estimate,
                 json.dumps(chunk.locator, sort_keys=True), chunk.ordinal, now),
            )
            if cur.rowcount:
                # FTS row keyed by the chunk's integer rowid (deterministic
                # mapping; deletes/updates are O(1) integer operations).
                title, qname = unit_titles.get(chunk.unit_id, (None, None))
                conn.execute(
                    "INSERT INTO fts_chunks(rowid, chunk_id, title,"
                    " qualified_name, text_content) VALUES(?,?,?,?,?)",
                    (cur.lastrowid, chunk.chunk_id,
                     _fts_searchable(title or ""),
                     _fts_searchable(qname or ""),
                     _fts_searchable(chunk.text_content)),
                )

        for symbol in bundle.symbols:
            conn.execute(
                "INSERT OR IGNORE INTO symbols(symbol_id, unit_id,"
                " source_revision_id, name, qualified_name, symbol_kind,"
                " language, signature, semantic_provider, confidence)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (symbol.symbol_id, symbol.unit_id, src.source_revision_id,
                 symbol.name, symbol.qualified_name, symbol.symbol_kind,
                 symbol.language, symbol.signature, symbol.semantic_provider,
                 symbol.confidence),
            )
        for fact in bundle.facts:
            conn.execute(
                "INSERT OR IGNORE INTO facts(fact_id, subject, predicate,"
                " value_json, value_type, evidence_chunk_id, confidence,"
                " is_derived) VALUES(?,?,?,?,?,?,?,0)",
                (fact.fact_id, fact.subject, fact.predicate, fact.value,
                 fact.value_type, fact.evidence_chunk_id, fact.confidence),
            )
        for edge in bundle.edges:
            conn.execute(
                "INSERT OR IGNORE INTO edges(edge_id, from_node_id, to_node_id,"
                " edge_type, evidence_chunk_id, provenance_type, confidence,"
                " attributes_json) VALUES(?,?,?,?,?,?,?,?)",
                (edge.edge_id, edge.from_node_id, edge.to_node_id,
                 edge.edge_type, edge.evidence_chunk_id, edge.provenance_type,
                 edge.confidence,
                 json.dumps(edge.attributes, sort_keys=True)),
            )
        return len(bundle.units)

    # -- generation validation (stage H) --------------------------------------

    def _validate_generation(self, conn, gen_id: str,
                             members: dict[str, str]) -> dict:
        member_count = conn.execute(
            "SELECT count(*) FROM generation_members WHERE generation_id=?",
            (gen_id,)).fetchone()[0]
        if member_count != len(members):
            raise ExtractorError(
                f"generation member count mismatch: {member_count} != "
                f"{len(members)}")

        unit_count = conn.execute(
            "SELECT count(*) FROM units u JOIN generation_members gm ON"
            " gm.source_revision_id = u.source_revision_id"
            " WHERE gm.generation_id=?", (gen_id,)).fetchone()[0]
        chunk_count = conn.execute(
            "SELECT count(*) FROM chunks c JOIN generation_members gm ON"
            " gm.source_revision_id = c.source_revision_id"
            " WHERE gm.generation_id=?", (gen_id,)).fetchone()[0]

        # every member chunk must have a live FTS row
        fts_count = conn.execute(
            "SELECT count(*) FROM fts_chunks f JOIN chunks c ON c.chunk_id ="
            " f.chunk_id JOIN generation_members gm ON gm.source_revision_id ="
            " c.source_revision_id WHERE gm.generation_id=?",
            (gen_id,)).fetchone()[0]
        if fts_count != chunk_count:
            raise ExtractorError(
                f"FTS coverage mismatch: {fts_count} rows for {chunk_count}"
                " generation chunks")

        # no chunk may point outside its generation
        orphan = conn.execute(
            "SELECT count(*) FROM chunks c WHERE c.source_revision_id IN"
            " (SELECT source_revision_id FROM generation_members WHERE"
            "  generation_id=?) AND c.unit_id NOT IN (SELECT unit_id FROM units"
            " WHERE source_revision_id IN (SELECT source_revision_id FROM"
            " generation_members WHERE generation_id=?))",
            (gen_id, gen_id)).fetchone()[0]
        if orphan:
            raise ExtractorError(f"{orphan} chunks reference foreign units")

        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            raise ExtractorError(
                f"foreign key violations: {fk_violations[:5]}")

        return {
            "member_count": member_count,
            "unit_count": unit_count,
            "chunk_count": chunk_count,
            "fts_count": fts_count,
            "validated_at": utc_now(),
        }

    # -- retention ------------------------------------------------------------

    def prune(self, keep_generations: int = 2) -> dict[str, int]:
        """Delete retired generations beyond the newest ``keep_generations``
        and cascade their now-unreferenced revisions/chunks/FTS rows.

        Always keeps the active generation. Returns deletion counts.
        """
        conn = self.artifact._conn
        active = self.artifact.active_generation_id
        retired = [row[0] for row in conn.execute(
            "SELECT generation_id FROM index_generations"
            " WHERE status='retired' ORDER BY committed_at DESC")]
        keep = set(retired[: max(keep_generations - 1, 0)])
        to_drop = [g for g in retired if g not in keep]
        dropped_rev = dropped_chunk = dropped_unit = 0
        with self.artifact.write_transaction() as conn:
            # defer FK checks to commit so unit hierarchies can be deleted
            # in any order within one transaction
            conn.execute("PRAGMA defer_foreign_keys=ON")
            for gen in to_drop:
                revs = [row[0] for row in conn.execute(
                    "SELECT source_revision_id FROM generation_members WHERE"
                    " generation_id=?", (gen,))]
                conn.execute("DELETE FROM generation_members WHERE generation_id=?",
                             (gen,))
                conn.execute("DELETE FROM index_generations WHERE generation_id=?",
                             (gen,))
                for rev in revs:
                    still = conn.execute(
                        "SELECT count(*) FROM generation_members WHERE"
                        " source_revision_id=?", (rev,)).fetchone()[0]
                    if still:
                        continue
                    chunk_rows = conn.execute(
                        "SELECT rowid, chunk_id FROM chunks WHERE"
                        " source_revision_id=?", (rev,)).fetchall()
                    for rowid, chunk_id in chunk_rows:
                        conn.execute("DELETE FROM fts_chunks WHERE rowid=?",
                                     (rowid,))
                    dropped_chunk += len(chunk_rows)
                    conn.execute("DELETE FROM facts WHERE evidence_chunk_id IN"
                                 " (SELECT chunk_id FROM chunks WHERE"
                                 " source_revision_id=?)", (rev,))
                    conn.execute("DELETE FROM chunks WHERE source_revision_id=?",
                                 (rev,))
                    dropped_unit += conn.execute(
                        "DELETE FROM units WHERE source_revision_id=?",
                        (rev,)).rowcount
                    conn.execute("DELETE FROM symbols WHERE source_revision_id=?",
                                 (rev,))
                    conn.execute("DELETE FROM extraction_runs WHERE"
                                 " source_revision_id=?", (rev,))
                    conn.execute("DELETE FROM edges WHERE evidence_chunk_id IS"
                                 " NOT NULL AND evidence_chunk_id NOT IN"
                                 " (SELECT chunk_id FROM chunks)")
                    conn.execute("DELETE FROM source_revisions WHERE"
                                 " source_revision_id=?", (rev,))
                    dropped_rev += 1
            self.artifact.audit("generation.prune", active,
                                {"dropped_generations": len(to_drop)})
        return {
            "generations_dropped": len(to_drop),
            "revisions_deleted": dropped_rev,
            "units_deleted": dropped_unit,
            "chunks_deleted": dropped_chunk,
        }
