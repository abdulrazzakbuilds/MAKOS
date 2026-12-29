"""Bounded graph expansion (architecture 17.6).

Walks typed relationships outward from seed units under hard limits:

* maximum hop count;
* per-edge-type allowlist;
* per-hop candidate limit and per-node fan-out cap;
* cycle detection;
* authorization (visibility) check on every traversed node.

Edges come from two places: the ``edges`` table (imports; extractor-
derived, with evidence chunks) and the unit hierarchy
(``units.parent_unit_id`` - structural containment). Module pseudo-nodes
(``module:<dotted.path>``) are resolved to the file unit with that
qualified name when one exists in the generation.

Test relationship: an import edge from a file under a test path into a
module is surfaced as ``tested_by`` (compiler-derived label on the reverse
direction).
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from .channels import Candidate, _content_key, _row_to_candidate

TEST_PATH_RE = re.compile(r"(^|/)(tests?|spec)(/|$)|(^|/)(test_|._test\.)",
                          re.IGNORECASE)


def _resolve_relative(import_path: str, from_module: str) -> str:
    """Resolve a relative import ('./x', '../auth/token', '.token') against
    the IMPORTING file's package directory (dirname of its module path).

    The module's own last segment is the file, not a directory: resolving
    '../lib/logger' from module a.b.token must land in a.b.lib.logger
    (sibling of auth), not a.b.auth.lib.logger.
    """
    import posixpath
    if not import_path.startswith("."):
        return import_path
    parts = from_module.split(".")
    base = "/" + "/".join(parts[:-1]) if len(parts) > 1 else ""
    rel = import_path[2:] if import_path.startswith("./") else import_path[1:]
    combined = posixpath.normpath(base + "/" + rel)
    return combined.lstrip("/").replace("/", ".")


def _match_module(module: str,
                  module_units: dict[str, str]) -> str | None:
    """Match a module reference to a file unit: exact dotted match first,
    then suffix match at a dot boundary (absolute import inside a
    workspace-prefixed module tree)."""
    if module in module_units:
        return module_units[module]
    for qualified, unit_id in module_units.items():
        if qualified.endswith("." + module) or qualified == module:
            return unit_id
    return None


class GraphExpander:
    def __init__(self, conn: sqlite3.Connection, gen_id: str,
                 visibilities: list[str]):
        self.conn = conn
        self.gen_id = gen_id
        self.vis_marks = ",".join("?" for _ in visibilities)
        self.vis = list(visibilities)
        # module pseudo-node -> file unit in this generation
        self._module_units: dict[str, str] | None = None

    def expand(self, seeds: list[Candidate], *, max_hops: int,
               allowed_edges: set[str], per_hop_limit: int = 10,
               fanout: int = 5,
               include_parents: bool = True) -> list[Candidate]:
        """Return graph-expanded candidates (hop >= 1). Never mutates seeds."""
        out: dict[str, Candidate] = {}
        visited_units: set[str] = {c.unit_id for c in seeds}
        visited_chunks: set[str] = {c.chunk_id for c in seeds}
        frontier = list(seeds)

        for hop in range(1, max_hops + 1):
            next_frontier: list[Candidate] = []
            added_this_hop = 0
            for seed in frontier:
                if added_this_hop >= per_hop_limit:
                    break
                neighbors = self._neighbors(
                    seed, allowed_edges, include_parents, visited_units,
                    hop)
                for cand in neighbors[:fanout]:
                    if cand.chunk_id in visited_chunks:
                        continue
                    visited_chunks.add(cand.chunk_id)
                    visited_units.add(cand.unit_id)
                    cand.hop = hop
                    out[cand.chunk_id] = cand
                    next_frontier.append(cand)
                    added_this_hop += 1
                    if added_this_hop >= per_hop_limit:
                        break
            if not next_frontier:
                break
            frontier = next_frontier
        return list(out.values())

    # -- internals --------------------------------------------------------------

    def _module_to_unit(self) -> dict[str, str]:
        """Module name -> file unit. Deterministic: rows are ordered by the
        source's logical path, and the FIRST file wins when several files
        share a module name (e.g. token.py and token.ts both strip to
        ...auth.token). Unordered joins here previously made graph expansion
        depend on workspace identity through member-row order."""
        if self._module_units is None:
            rows = self.conn.execute(
                "SELECT u.qualified_name, u.unit_id FROM units u"
                " JOIN source_revisions sr ON"
                "  sr.source_revision_id = u.source_revision_id"
                " JOIN sources s ON s.source_id = sr.source_id"
                " JOIN generation_members gm ON"
                "  gm.source_revision_id = u.source_revision_id"
                " WHERE gm.generation_id = ? AND u.unit_kind = 'file'"
                " AND u.qualified_name IS NOT NULL"
                " ORDER BY u.qualified_name, s.logical_uri, u.unit_id",
                (self.gen_id,),
            ).fetchall()
            modules: dict[str, str] = {}
            for qname, unit_id in rows:
                modules.setdefault(qname, unit_id)  # first-by-path wins
            self._module_units = modules
        return self._module_units

    def _neighbors(self, seed: Candidate, allowed_edges: set[str],
                   include_parents: bool, visited: set[str],
                   hop: int) -> list[Candidate]:
        results: list[Candidate] = []
        reasons: list[str] = []

        # 1) unit hierarchy: parent unit's signature/outline chunk
        if include_parents and "parent" in allowed_edges:
            parent = self._parent_chunk(seed.unit_id)
            if parent is not None and parent.unit_id not in visited:
                parent.reasons.append("graph:parent_context")
                results.append(parent)

        # 2) edges table: outgoing + incoming, type-filtered
        if {"imports", "references", "tested_by"} & allowed_edges:
            for cand, reason in self._edge_neighbors(seed, allowed_edges):
                if cand.unit_id not in visited:
                    cand.reasons.append(reason)
                    results.append(cand)

        # dedupe by chunk
        seen: set[str] = set()
        unique: list[Candidate] = []
        for cand in results:
            if cand.chunk_id not in seen:
                seen.add(cand.chunk_id)
                unique.append(cand)
        return unique

    def _parent_chunk(self, unit_id: str) -> Candidate | None:
        row = self.conn.execute(
            "SELECT parent_unit_id FROM units WHERE unit_id = ?",
            (unit_id,),
        ).fetchone()
        if not row or not row[0]:
            return None
        return self._chunk_of_unit(row[0],
                                   ("symbol_signature", "file_outline",
                                    "paragraph", "table", "section"))

    def _edge_neighbors(self, seed: Candidate,
                        allowed_edges: set[str]) -> list[tuple[Candidate, str]]:
        out: list[tuple[Candidate, str]] = []
        module_units = self._module_to_unit()
        seed_file = self._file_of_unit(seed.unit_id)
        if not seed_file:
            return out

        # pseudo-node aliases that resolve to the seed's file unit: an edge
        # written as require_auth.ts -> module:../auth/token must be found
        # when expanding FROM token.ts (whose file unit that module is).
        seed_nodes = {seed.unit_id, seed_file}
        node_ids = set(seed_nodes)
        for qualified, unit_id in module_units.items():
            if unit_id == seed_file:
                node_ids.add(f"module:{qualified}")
        # module strings used by edges may differ from the file's qualified
        # name (absolute vs workspace-relative imports) - include every
        # endpoint that RESOLVES to the seed file.
        endpoints = self.conn.execute(
            "SELECT DISTINCT from_node_id FROM edges"
            " WHERE from_node_id LIKE 'module:%'"
            " UNION SELECT DISTINCT to_node_id FROM edges"
            " WHERE to_node_id LIKE 'module:%'"
        ).fetchall()
        seed_module_names = {q for q, u in module_units.items()
                             if u == seed_file}
        for (endpoint,) in endpoints:
            module = endpoint[len("module:"):]
            if module in seed_module_names:
                node_ids.add(endpoint)
                continue
            if _match_module(module, module_units) == seed_file:
                node_ids.add(endpoint)
        node_ids.discard(None)
        # CRITICAL for determinism: iterate in SORTED order. A raw set's
        # iteration order depends on PYTHONHASHSEED; it would flow into the
        # SQL IN(...) parameter order, which changes result row order (index
        # probes follow parameter order), which changes which neighbors
        # survive the fan-out cap. Sorting pins retrieval results across
        # processes and machines.
        id_list = sorted(node_ids)
        marks = ",".join("?" for _ in id_list)
        rows = self.conn.execute(
            f"SELECT edge_id, from_node_id, to_node_id, edge_type,"
            f" provenance_type, confidence, attributes_json FROM edges"
            f" WHERE from_node_id IN ({marks}) OR to_node_id IN ({marks})",
            id_list + id_list,
        ).fetchall()

        def resolve(node: str, context_node: str) -> str | None:
            """Map an edge endpoint to a unit id. Module pseudo-nodes
            resolve through the module table; RELATIVE imports resolve in
            the directory context of the OTHER endpoint (the file that
            wrote the import), not the seed."""
            if node in seed_nodes or not node.startswith("module:"):
                return node
            module = node[len("module:"):]
            if module.startswith("."):
                if context_node.startswith("module:"):
                    ctx = context_node[len("module:"):]
                else:
                    ctx = self._module_of_unit(context_node)
                if ctx:
                    module = _resolve_relative(module, ctx)
            unit = _match_module(module, module_units)
            return unit

        seen_edges: set[str] = set()
        for edge_id, from_node, to_node, edge_type, prov, conf, attrs_json in rows:
            if edge_id in seen_edges:
                continue
            seen_edges.add(edge_id)
            if edge_type not in allowed_edges:
                continue
            from_resolved = resolve(from_node, to_node)
            to_resolved = resolve(to_node, from_node)
            if from_resolved in seed_nodes:
                other_node, other_resolved = to_node, to_resolved
                direction = "out"
            elif to_resolved in seed_nodes:
                other_node, other_resolved = from_node, from_resolved
                direction = "in"
            else:
                continue
            if other_resolved in seed_nodes or other_resolved is None:
                continue
            target_unit = other_resolved
            reason = f"graph:{edge_type}"
            if direction == "in" and edge_type == "imports":
                from_path = self._path_of_unit(from_resolved)
                if from_path and TEST_PATH_RE.search(from_path):
                    reason = "graph:tested_by"
            cand = self._chunk_of_unit(
                target_unit,
                ("file_outline", "symbol_signature", "import", "paragraph"),
            )
            if cand is not None:
                out.append((cand, reason))
        # SQL row order follows the IN(...) parameter order, which is
        # id-sorted and therefore workspace-dependent; order neighbors by
        # content position so fan-out truncation is deterministic and
        # workspace-independent.
        out.sort(key=lambda pair: _content_key(pair[0]))
        return out

    def _file_of_unit(self, unit_id: str) -> str | None:
        row = self.conn.execute(
            "WITH RECURSIVE up(id, parent) AS ("
            " SELECT unit_id, parent_unit_id FROM units WHERE unit_id = ?"
            " UNION ALL"
            " SELECT u.unit_id, u.parent_unit_id FROM units u"
            "  JOIN up ON up.parent = u.unit_id)"
            " SELECT id FROM up WHERE parent IS NULL LIMIT 1",
            (unit_id,),
        ).fetchone()
        return row[0] if row else None

    def _path_of_unit(self, unit_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT s.logical_uri FROM units u"
            " JOIN source_revisions sr ON sr.source_revision_id = u.source_revision_id"
            " JOIN sources s ON s.source_id = sr.source_id"
            " WHERE u.unit_id = ?", (unit_id,)).fetchone()
        return row[0] if row else None

    def _module_of_unit(self, unit_id: str | None) -> str | None:
        if not unit_id:
            return None
        row = self.conn.execute(
            "SELECT qualified_name FROM units WHERE unit_id = ?",
            (unit_id,)).fetchone()
        return row[0] if row else None

    def _chunk_of_unit(self, unit_id: str, kinds: tuple[str, ...]) -> Candidate | None:
        marks = ",".join("?" for _ in kinds)
        sql = (
            "SELECT c.chunk_id, c.unit_id, sr.source_id, c.source_revision_id,"
            " u.title AS unit_title, u.qualified_name AS unit_qname,"
            " c.chunk_kind, u.unit_kind, s.source_kind, s.logical_uri AS path,"
            " c.text_content, c.locator_json, c.content_sha256,"
            " c.token_estimate, u.attributes_json"
            " FROM chunks c"
            " JOIN source_revisions sr ON sr.source_revision_id = c.source_revision_id"
            " JOIN sources s ON s.source_id = sr.source_id"
            " JOIN units u ON u.unit_id = c.unit_id"
            " JOIN generation_members gm ON gm.source_id = s.source_id"
            "  AND gm.source_revision_id = c.source_revision_id"
            "  AND gm.generation_id = ?"
            f" WHERE s.visibility_label IN ({self.vis_marks})"
            f" AND c.unit_id = ? AND c.chunk_kind IN ({marks})"
        )
        row = self.conn.execute(
            sql, [self.gen_id] + self.vis + [unit_id] + list(kinds)
        ).fetchone()
        return _row_to_candidate(row) if row else None
