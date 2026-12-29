# MCTX API Specification (SDK, CLI, HTTP, MCP)

## Python SDK (`mctx.sdk.MCTXClient`)

| method | purpose |
|---|---|
| `create_workspace(name)` | create a new artifact (fails if file exists) |
| `open(readonly=None)` | open with the spec reader algorithm |
| `compile(roots, policy=None, extra_ignore=None, options=None)` | ingest + index (idempotent, incremental); returns `CompileReport` |
| `refresh(roots, ...)` | alias — incremental refresh |
| `retrieve(query, task_type=, token_budget=, detail_level=, max_graph_hops=, visibilities=, profile=)` | budgeted context bundle |
| `expand(handle, additional_budget)` | progressive expansion |
| `inspect()` / `stats()` | metadata / counts+freshness+size |
| `verify(deep=False)` | full verification report |
| `close()` | release the artifact handle |

`ContextBundle` exposes `.status`, `.items`, `.token_accounting`,
`.omissions`, `.coverage`, `.expand_handle`, `.to_dict()` and
`.render()` — the exact token-counted envelope to paste into a model
request. SDKs must never silently switch token-counting method; the
accounting block always names `method` and `tokenizer_id`.

Retrieve options: `task_type` ∈ `general, qa, coding, debugging, review,
sql, configuration, data`; `detail_level` ∈ `map, structure, evidence`;
`visibilities` ⊆ `public, workspace, restricted, confidential` (default
all — a *local* artifact trusts its reader; server deployments must set
this from verified identity, see SECURITY.md).

## CLI

```
mctx init <workspace> --output FILE [--json]
mctx add FILE ROOT... [--json]      # register persistent source roots
mctx index FILE [ROOT...] [--json]  # compile; stored roots when none given
mctx query FILE "query" [--budget N] [--task T] [--detail D] [--hops N]
           [--profile FILE] [--render]
mctx pack FILE "query" --output OUT [--budget N] [--task T]
             [--profile FILE] [--json]   # write model-ready envelope
mctx expand FILE HANDLE [--budget N] [--render]
mctx diff FILE [--against GEN] [--json]  # compare generations
mctx inspect FILE [--json]
mctx stats FILE [--json]
mctx verify FILE [--deep] [--json]
mctx prune FILE [--keep N] [--json]
mctx profile-validate FILE [--json]
mctx serve FILE [--allow-refresh]    # experimental MCP stdio server
mctx serve-http [ARTIFACTS...] [--host H] [--port P] [--read-only]
```

Exit codes: `0` success · `1` operational error · `2` usage ·
`3` verification failed. Query results are JSON by default (the envelope
is a field-level artifact — `--render` prints the model-ready text).

## Error contract

Every error carries `code`, `message`, `retryable` and optional `details`:

`MCTX_INVALID_ARTIFACT`, `MCTX_UNSUPPORTED_FORMAT_VERSION`,
`MCTX_SOURCE_ACCESS_DENIED`, `MCTX_POLICY_BLOCKED`,
`MCTX_EXTRACTOR_FAILED`, `MCTX_EXTRACTOR_TIMEOUT` (retryable),
`MCTX_TOKEN_BUDGET_TOO_SMALL`, `MCTX_INSUFFICIENT_EVIDENCE`,
`MCTX_GENERATION_NOT_READY`, `MCTX_SOURCE_CHANGED` (retryable),
`MCTX_INVALID_IR`, `MCTX_INVALID_PROFILE`, `MCTX_HANDLE_INVALID`,
`MCTX_INVALID_LOCATOR`.

## Context profiles

Declarative YAML/JSON (never executable — forbidden keys are rejected by
the validator). Fields: `profile_id`, `version`, `source_scope.include/
exclude` (globs), `retrieval.{task_type, detail_level, exactness,
graph.{max_hops, allowed_edges}, token_budget_default, include_tests,
include_parent_context, include_summaries, include_exact_quotes,
include_code_bodies}`, `security.{visibilities, source_kinds}`.
See `examples/profiles/authentication-debugging.yaml`.

## HTTP API (`pip install mctx[server]`, ADR-018)

`mctx serve-http [ARTIFACTS...] [--host H] [--port P] [--read-only]` or
`uvicorn mctx.server:create_app --factory`. Interactive OpenAPI docs at
`/docs`. All responses JSON; errors follow the MCTX error contract with
mapped status codes (400/403/404-context/409/504).

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/artifacts` | create + register an artifact |
| POST | `/v1/artifacts/register` | register an existing artifact |
| GET | `/v1/artifacts` | list registered artifacts |
| GET | `/v1/artifacts/{id}/stats` | counts, freshness, size |
| POST | `/v1/artifacts/{id}/index` | compile sources (initial) |
| POST | `/v1/artifacts/{id}/refresh` | incremental refresh (stored roots) |
| POST | `/v1/artifacts/{id}/retrieve` | budgeted context bundle |
| POST | `/v1/artifacts/{id}/expand` | expand a prior handle |
| GET | `/v1/artifacts/{id}/sources` | source catalogue (paginated) |
| GET | `/v1/artifacts/{id}/chunks/{chunk_id}` | exact stored chunk |
| POST | `/v1/artifacts/{id}/verify` | integrity verification |
| GET | `/v1/health` | liveness + registry size |

Auth is a **deployment responsibility** (front with your gateway/IdP);
`--read-only` (the Docker default) disables write endpoints. One writer
per artifact (serialized compiles); concurrent reads (WAL).

## MCP server (experimental)

JSON-RPC 2.0 over stdio: `initialize`, `tools/list`, `tools/call`, `ping`.
Tools: `mctx_inspect`, `mctx_search` (titles/paths only, no large
payloads), `mctx_retrieve` (budgeted bundle + envelope), `mctx_expand`,
`mctx_read_source` (exact stored chunk by id), and `mctx_refresh` — a
separately-permissioned write tool present ONLY when the server starts
with `--allow-refresh`. Tool failures return `isError` results with the
structured error payload, not JSON-RPC errors, so agents can see the
reason. Deletion and egress control are never model-callable. Status:
experimental subset — see ADR-008.
