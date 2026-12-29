# ADR-016 — Retrieval determinism: content-derived ordering everywhere

**Decision:** every ordering that can influence retrieval results must be
derived from artifact CONTENT (paths, locators, kinds), never from
identity hashes (which embed the workspace name) or from Python set
iteration order (which depends on PYTHONHASHSEED).
**Status: implemented; verified by differential testing across processes
and workspace names.**

## The three defects found (and how)

Differential testing — running the identical benchmark corpus under
different workspace names and fresh processes and comparing per-task
token totals — exposed three distinct determinism defects that ordinary
unit tests could not catch (each was self-consistent within a run):

1. **Hash-seed-dependent SQL parameter order.** `GraphExpander` built a
   Python set of node ids and passed `list(node_ids)` as the `IN (...)`
   parameters. Set iteration order depends on string hashes
   (PYTHONHASHSEED); SQLite index probes return rows in parameter order,
   so the neighbor row order — and therefore which neighbors survived the
   fan-out cap — varied per process. Fix: iterate `sorted(node_ids)` and
   order final results by a content key.

2. **Identity-hash tie-breaking in ranking.** Equal-score candidates were
   ordered by `chunk_id`, which is uuidv5-derived and embeds the workspace
   identity: the same corpus indexed under a different workspace name
   broke score ties differently. Fix: tie-break on (path, line, kind)
   before the id.

3. **Workspace-dependent join order through `generation_members`.**
   Members were inserted in `source_id` order (hash-derived), so every
   ORDER-BY-less join through the table — including the module-name
   resolution table — returned rows in a workspace-dependent order. A
   module-name collision (`token.py` / `token.ts` both strip to
   `...auth.token`) made this visible: the dict's last-wins resolution
   flipped between the two files per workspace. Fix: insert members in
   logical-URI order and resolve module collisions deterministically
   (first by path wins).

A related correctness fix fell out of the investigation: relative imports
(`'../auth/token'`, `'.token'`) are now resolved against the IMPORTING
file's package directory in the edge's own context, not against the
seed's module path.

## The rule going forward

Any new code path that turns a `set` into SQL parameters, a sort key, or
an iteration order must either sort by a content key first or prove the
order cannot affect selection. The regression test
`test_retrieval_deterministic_same_artifact` guards the in-process case;
cross-process differential testing is part of the benchmark workflow.
