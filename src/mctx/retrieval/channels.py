"""Candidate retrieval channels (architecture 17.3).

MVP channels (all deterministic, no embedding model required - ADR-004):

* **exact**: identifier / symbol / path equality (strongest signal);
* **lexical**: FTS5 BM25 over chunk text with generation+visibility filters;
* **structural**: heading-path and file-outline lookups.

Every channel returns candidates already filtered to the caller's visible
sources and the pinned generation - unauthorized content never enters the
ranking pipeline (invariant I-03).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .query import NormalizedQuery

# chunk kinds visible per detail level (progressive disclosure, arch 17.5)
_DETAIL_KINDS = {
    "map": {"file_outline", "import", "front_matter"},
    "structure": {"file_outline", "import", "front_matter", "symbol_signature",
                  "config_key", "docstring", "paragraph", "list", "table"},
    "evidence": None,  # everything
}


def apply_detail_level(candidates: list["Candidate"],
                       detail_level: str) -> list["Candidate"]:
    """Filter candidates to the chunk kinds of a detail level (17.5)."""
    kinds = _DETAIL_KINDS.get(detail_level)
    if kinds is None:
        return candidates
    return [c for c in candidates if c.chunk_kind in kinds]


@dataclass
class Candidate:
    chunk_id: str
    unit_id: str
    source_id: str
    source_revision_id: str
    title: str | None
    qualified_name: str | None
    chunk_kind: str
    unit_kind: str
    source_kind: str
    path: str
    text: str
    locator: dict[str, Any]
    content_sha256: str
    token_estimate: int
    attributes: dict[str, Any] = field(default_factory=dict)
    signals: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    score: float = 0.0
    hop: int = 0

    def to_item(self) -> dict[str, Any]:
        from ..hashing import sha256_text
        return {
            "chunk_id": self.chunk_id,
            "unit_id": self.unit_id,
            "source_id": self.source_id,
            "source_revision_id": self.source_revision_id,
            "title": self.title,
            "kind": self.chunk_kind,
            "unit_kind": self.unit_kind,
            "source_kind": self.source_kind,
            "path": self.path,
            "content": self.text,
            "locator": self.locator,
            "content_sha256": self.content_sha256,
            "derived": False,
            "trust_class": "source_evidence",
            "token_estimate": self.token_estimate,
            "retrieval_reasons": sorted(set(self.reasons)),
            "signals": {k: round(v, 4) for k, v in self.signals.items()},
            "score": round(self.score, 4),
        }


_GENERATION_FILTER = """
  JOIN generation_members gm
    ON gm.source_id = s.source_id
   AND gm.source_revision_id = c.source_revision_id
   AND gm.generation_id = :gen_id
  JOIN units u ON u.unit_id = c.unit_id
"""  # documented join shape used by the channel SQL below (inline)


def _candidate_sql() -> str:
    """Shared SELECT over generation-visible chunks."""
    return (
        "SELECT c.chunk_id, c.unit_id, sr.source_id, c.source_revision_id,"
        " u.title AS unit_title, u.qualified_name AS unit_qname,"
        " c.chunk_kind, u.unit_kind, s.source_kind, s.logical_uri AS path,"
        " c.text_content, c.locator_json, c.content_sha256, c.token_estimate,"
        " u.attributes_json"
        " FROM chunks c"
        " JOIN source_revisions sr ON sr.source_revision_id = c.source_revision_id"
        " JOIN sources s ON s.source_id = sr.source_id"
        " JOIN units u ON u.unit_id = c.unit_id"
    )


def _row_to_candidate(row: sqlite3.Row) -> Candidate:
    import json
    return Candidate(
        chunk_id=row["chunk_id"],
        unit_id=row["unit_id"],
        source_id=row["source_id"],
        source_revision_id=row["source_revision_id"],
        title=row["unit_title"],
        qualified_name=row["unit_qname"],
        chunk_kind=row["chunk_kind"],
        unit_kind=row["unit_kind"],
        source_kind=row["source_kind"],
        path=row["path"],
        text=row["text_content"],
        locator=json.loads(row["locator_json"]),
        content_sha256=row["content_sha256"],
        token_estimate=row["token_estimate"] or 0,
        attributes=json.loads(row["attributes_json"] or "{}"),
    )


def _content_key(cand: Candidate) -> tuple:
    """Deterministic, workspace-independent ordering key for a candidate.

    Chunk/unit ids are uuidv5-derived and embed the workspace identity, so
    any ordering that touches ids before content makes equal-score selection
    depend on the workspace NAME. Channel outputs are ordered by content
    position first; ids appear only as the final tie-break.
    """
    loc = cand.locator or {}
    return (
        cand.path,
        loc.get("line_start", 0) or 0,
        loc.get("row_start", 0) or 0,
        cand.chunk_kind,
        cand.chunk_id,
    )


def exact_channel(conn: sqlite3.Connection, gen_id: str, nq: NormalizedQuery,
                  visibilities: list[str]) -> list[Candidate]:
    """Exact identifier / symbol / path matches (FR-RET-002)."""
    out: dict[str, Candidate] = {}
    if not nq.identifiers and not nq.paths:
        return []
    vis_marks = ",".join("?" for _ in visibilities)
    ident_conditions = []
    ident_params: list[Any] = []
    idents = nq.identifiers + nq.paths
    for ident in idents[:12]:
        for pattern in (ident, ident.lower(), ident.upper()):
            ident_conditions.append(
                "(sym.name = ? OR sym.qualified_name = ? OR u.qualified_name = ?"
                " OR s.logical_uri LIKE ?)")
            ident_params.extend([pattern, pattern, pattern, "%" + pattern])
    if not ident_conditions:
        return []
    sql = (
        "SELECT DISTINCT c.chunk_id, c.unit_id, sr.source_id,"
        " c.source_revision_id, u.title AS unit_title,"
        " u.qualified_name AS unit_qname, c.chunk_kind, u.unit_kind,"
        " s.source_kind, s.logical_uri AS path, c.text_content,"
        " c.locator_json, c.content_sha256, c.token_estimate,"
        " u.attributes_json"
        " FROM chunks c"
        " JOIN source_revisions sr ON sr.source_revision_id = c.source_revision_id"
        " JOIN sources s ON s.source_id = sr.source_id"
        " JOIN units u ON u.unit_id = c.unit_id"
        " JOIN symbols sym ON sym.unit_id = u.unit_id"
        " JOIN generation_members gm ON gm.source_id = s.source_id"
        "  AND gm.source_revision_id = c.source_revision_id"
        "  AND gm.generation_id = ?"
        f" WHERE s.visibility_label IN ({vis_marks})"
        " AND (" + " OR ".join(ident_conditions) + ")"
        " AND c.chunk_kind IN ('symbol_signature','symbol_body','file_outline')"
    )
    # bind order matches SQL: generation, visibilities, identifier patterns
    rows = conn.execute(
        sql, [gen_id] + list(visibilities) + ident_params
    ).fetchall()
    for row in rows:
        cand = _row_to_candidate(row)
        if cand.chunk_id not in out:
            cand.signals["exact"] = 1.0
            cand.reasons.append("exact_identifier_match")
            out[cand.chunk_id] = cand
    # deterministic, workspace-independent output order (SQL DISTINCT row
    # order is id-dependent and would leak into RRF rank assignment)
    return sorted(out.values(), key=_content_key)


def lexical_channel(conn: sqlite3.Connection, gen_id: str, nq: NormalizedQuery,
                    visibilities: list[str], limit: int = 120) -> list[Candidate]:
    """FTS5 BM25 lexical retrieval (FR-RET-003).

    FTS matches over ALL retained revisions; results are then joined to the
    pinned generation + visibility filter, so stale revisions and hidden
    sources can never surface.

    The candidate limit is deliberately generous (120): a tight limit made
    borderline evidence slip in/out depending on what else matched (found
    via the reference benchmark, where indexing one more file displaced a
    true-evidence chunk from the top-50). Precision is enforced downstream
    by the packer's relevance gate, not by starving the candidate pool.
    """
    if not nq.fts_query or nq.fts_query == '""':
        return []
    try:
        fts_rows = conn.execute(
            "SELECT chunk_id, bm25(fts_chunks) AS rank FROM fts_chunks"
            " WHERE fts_chunks MATCH ? ORDER BY rank LIMIT ?",
            (nq.fts_query, limit * 4),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    if not fts_rows:
        return []
    chunk_ids = [r[0] for r in fts_rows]
    rank_map = {r[0]: r[1] for r in fts_rows}
    vis_marks = ",".join("?" for _ in visibilities)
    marks = ",".join("?" for _ in chunk_ids)
    sql = (
        "SELECT c.chunk_id, c.unit_id, sr.source_id, c.source_revision_id,"
        " u.title AS unit_title, u.qualified_name AS unit_qname,"
        " c.chunk_kind, u.unit_kind, s.source_kind, s.logical_uri AS path,"
        " c.text_content, c.locator_json, c.content_sha256, c.token_estimate,"
        " u.attributes_json"
        " FROM chunks c"
        " JOIN source_revisions sr ON sr.source_revision_id = c.source_revision_id"
        " JOIN sources s ON s.source_id = sr.source_id"
        " JOIN units u ON u.unit_id = c.unit_id"
        " JOIN generation_members gm ON gm.source_id = s.source_id"
        "  AND gm.source_revision_id = c.source_revision_id"
        "  AND gm.generation_id = ?"
        f" WHERE s.visibility_label IN ({vis_marks})"
        f" AND c.chunk_id IN ({marks})"
    )
    rows = conn.execute(sql, [gen_id] + list(visibilities) + chunk_ids).fetchall()
    out: list[Candidate] = []
    for row in rows:
        cand = _row_to_candidate(row)
        cand.signals["bm25"] = float(rank_map.get(cand.chunk_id, 0.0))
        cand.reasons.append("lexical_match")
        out.append(cand)
    # bm25 primary (lower = better); content key breaks rank ties so the
    # order (and therefore RRF rank assignment) is workspace-independent
    out.sort(key=lambda c: (c.signals["bm25"],) + _content_key(c))
    return out[:limit]


def structural_channel(conn: sqlite3.Connection, gen_id: str,
                       nq: NormalizedQuery, visibilities: list[str],
                       limit: int = 60) -> list[Candidate]:
    """Structural retrieval: heading paths, file outlines, unit titles."""
    if not nq.terms and not nq.phrases:
        return []
    vis_marks = ",".join("?" for _ in visibilities)
    conditions = []
    cond_params: list[Any] = []
    for phrase in nq.phrases[:6] + nq.terms[:12]:
        conditions.append("(u.title LIKE ? OR u.qualified_name LIKE ?)")
        cond_params.extend([f"%{phrase}%", f"%{phrase}%"])
    if not conditions:
        return []
    sql = (
        "SELECT c.chunk_id, c.unit_id, sr.source_id, c.source_revision_id,"
        " u.title AS unit_title, u.qualified_name AS unit_qname,"
        " c.chunk_kind, u.unit_kind, s.source_kind, s.logical_uri AS path,"
        " c.text_content, c.locator_json, c.content_sha256, c.token_estimate,"
        " u.attributes_json"
        " FROM chunks c"
        " JOIN source_revisions sr ON sr.source_revision_id = c.source_revision_id"
        " JOIN sources s ON s.source_id = sr.source_id"
        " JOIN units u ON u.unit_id = c.unit_id"
        " JOIN generation_members gm ON gm.source_id = s.source_id"
        "  AND gm.source_revision_id = c.source_revision_id"
        "  AND gm.generation_id = ?"
        f" WHERE s.visibility_label IN ({vis_marks})"
        " AND (" + " OR ".join(conditions) + ")"
        " AND c.chunk_kind IN ('file_outline','symbol_signature','paragraph',"
        "   'table','section','table_rows')"
    )
    # bind order matches SQL: generation, visibilities, condition params
    rows = conn.execute(
        sql, [gen_id] + list(visibilities) + cond_params
    ).fetchall()
    out: dict[str, Candidate] = {}
    for row in rows:
        cand = _row_to_candidate(row)
        if cand.chunk_id not in out:
            cand.signals["structural"] = 0.6
            cand.reasons.append("structural_match")
            out[cand.chunk_id] = cand
    return sorted(out.values(), key=_content_key)[:limit]
