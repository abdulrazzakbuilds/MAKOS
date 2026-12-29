# MCTX Use Cases

Twelve concrete scenarios showing who uses MCTX, how, and what the
acceptance criteria are. Every scenario is runnable today with the CLI,
Python SDK, or MCP server. Commands assume an artifact named
`workspace.mctx`.

---

## UC-01 — Compile a repository once, query it many times

**Actor:** developer with a large codebase.
**Goal:** stop re-reading/pasting the whole repo into AI tools for every
question.

```bash
mctx init acme --output workspace.mctx
mctx index workspace.mctx ./src ./docs
mctx query workspace.mctx "where is rate limiting enforced?" \
    --task coding --budget 4000 --render
```

**What happens:** sources are fingerprinted (SHA-256), extracted into
units/chunks/symbols, indexed (FTS5 + relational), and committed as an
atomic index generation. Each later query retrieves only relevant evidence
with exact file:line provenance.

**Acceptance:** re-running `index` is a no-op on unchanged files; every
returned item carries `source_revision_id` + `locator`; `mctx verify
--deep` passes.

---

## UC-02 — Agent retrieves task-scoped evidence within a token budget

**Actor:** an AI agent (SDK or MCP).

```python
from mctx import MCTXClient

client = MCTXClient("workspace.mctx")
result = client.retrieve(
    "How does token validation work?",
    task_type="coding",
    token_budget=4000,
)
if result.status == "insufficient":
    ask_user_for_clarification()          # engine refuses to guess
envelope = result.render()                 # paste into model request
```

**What happens:** exact + lexical + structural channels are fused (RRF +
term coverage), graph expansion pulls in dependencies/tests, the packer
fits the *full serialized envelope* under budget and reports omissions.

**Acceptance:** `token_accounting.used <= budget`, method labeled
(`estimated` / `exact_tokenizer`), omissions counted with reasons.

---

## UC-03 — IDE / MCP-assisted debugging session

**Actor:** developer using an MCP-capable AI IDE/assistant.

```bash
mctx serve workspace.mctx        # JSON-RPC 2.0 over stdio
```

The host exposes `mctx_search` (lightweight candidate discovery),
`mctx_retrieve` (budgeted bundle), `mctx_expand`, `mctx_read_source`
(exact chunk by id), `mctx_inspect`. Indexing and deletion are
deliberately not model-callable tools.

**Acceptance:** the agent can navigate a codebase without loading whole
files; every citation resolves to a real chunk id and locator.

---

## UC-04 — Documentation Q&A with section provenance

**Actor:** any user asking "what does the documentation say about X?"

```bash
mctx query workspace.mctx "what is the key rotation policy?" \
    --task qa --budget 2500
```

**What happens:** Markdown sections are extracted with heading-path
locators (`document_section`), so answers cite
`docs/authentication.md :: Authentication > Key rotation, lines 30-35`,
not a floating text blob.

**Acceptance:** every documentation item's locator round-trips to the
exact heading path and line range in the source file.

---

## UC-05 — Configuration and structured-data lookup

**Actor:** engineer asking about config keys, JSON/YAML/TOML settings, or
CSV data.

```bash
mctx query workspace.mctx "what is the access token TTL?" \
    --task configuration --budget 2000
mctx query workspace.mctx "what email and role does user u_1002 have?" \
    --task data --budget 1500
```

**What happens:** structured extractors record key paths and row ranges
as locators; the answer cites `config/app.yaml :: auth` or
`data/users.csv :: rows 2-2`. Values under sensitive keys are redacted.

**Acceptance:** key-path/row locators are exact; redacted values never
appear in any chunk (checked by tests).

---

## UC-06 — Incremental refresh after source edits

**Actor:** developer during active coding.

```bash
# edit src/auth/token.ts ...
mctx index workspace.mctx ./src ./docs
```

**What happens:** unchanged files are skipped; the edited file gets a new
immutable revision; only affected chunks/symbols/edges are regenerated; a
new generation is activated atomically. Old generations stay queryable
(pinned) until pruned.

**Acceptance:** a crash mid-index leaves the previous generation active
(verified by failure-injection tests); deleted files disappear from new
queries via tombstones.

---

## UC-07 — Evidence expansion when the first bundle is not enough

**Actor:** an agent whose first retrieval missed something.

```python
result = client.retrieve("session validation", token_budget=1200)
more = client.expand(result.expand_handle, additional_budget=2000)
```

**What happens:** the HMAC-signed handle binds the original query,
generation, and visibility set; expansion re-runs retrieval with the
current visibility policy and chains the result to the parent context.

**Acceptance:** tampered or expired handles are rejected; the expanded
bundle stays within the additional budget; provenance chain recorded.

---

## UC-08 — Compliance: prove exactly what was sent to a model

**Actor:** security/compliance reviewer.

```bash
mctx inspect workspace.mctx --json
sqlite3 workspace.mctx "SELECT action, subject, occurred_at FROM audit_events"
```

**What happens:** every compile/prune/tombstone writes a content-free
audit event; every retrieved item carries `content_sha256`; the rendered
envelope (the exact string that was token-counted) can be archived
verbatim as evidence.

**Acceptance:** for any past answer, the reviewer can reproduce which
chunks (ids + hashes + locators) constituted it.

---

## UC-09 — Secret and sensitive-data governance

**Actor:** organization indexing repositories that may contain
credentials.

**What happens at ingest:** credential filenames (`.env`, `id_rsa`,
`secrets.yaml`, …) and credential extensions (`.pem`, `.key`, …) are
blocked; structural secret material (PEM blocks, AWS `AKIA…` keys,
GitHub/JWT/Slack tokens) blocks the whole file; sensitive *key values*
inside structured files are redacted to `[REDACTED]`. Blocked items are
reported with reasons — never silently skipped.

**Acceptance:** blocked content never enters the artifact (tested);
secret-scan findings never contain the matched text.

---

## UC-10 — Portable handoff and backup

**Actor:** engineer moving work between machines or archiving a snapshot.

```python
from mctx.artifact import Artifact
Artifact.open("workspace.mctx").backup_to("handoff.mctx")
```

**Then on the destination:** `mctx verify handoff.mctx --deep` (reader
verification: application id, schema version, integrity, foreign keys,
FTS coverage, hash spot-checks).

**Acceptance:** the artifact is one self-contained SQLite file; a
cleanly closed artifact opens on any supported machine without the
original compiler.

---

## UC-11 — Multi-visibility serving

**Actor:** a service indexing sources with different sensitivity.

**What happens:** every source carries a visibility label
(`public` / `workspace` / `restricted` / `confidential`); retrieval
filters invisible sources *before* ranking, so they cannot leak through
results, snippets, or omission metadata. Callers declare their visibility
set per query.

**Acceptance:** a confidential-marked source never appears (nor is its
existence revealed) for callers without the label — verified by tests.

---

## UC-12 — CI integration

**Actor:** team wanting artifact integrity checks in automation.

```yaml
# GitHub Actions step
- run: pip install -e .
- run: mctx index repo.mctx ./src
- run: mctx verify repo.mctx --deep     # exit code 3 fails the build
```

**What happens:** all CLI commands emit machine-readable JSON and
meaningful exit codes (0 ok / 1 error / 2 usage / 3 verification failed),
making them composable in pipelines.

**Acceptance:** a corrupted or tampered artifact fails the build with a
specific reason.

---

## UC-13 — Serve retrieval over HTTP to other systems

**Actor:** a service that wants MCTX retrieval without embedding the
Python library.

```bash
pip install "mctx[server]"
mctx serve-http ./workspace.mctx --port 8000
# interactive OpenAPI docs at http://127.0.0.1:8000/docs
curl -s localhost:8000/v1/artifacts/register -d '{"path":"workspace.mctx"}'   -H 'content-type: application/json'
curl -s localhost:8000/v1/artifacts/<id>/retrieve   -H 'content-type: application/json'   -d '{"query":"How does token validation work?","token_budget":3000}'
```

**What happens:** a thread-safe registry serves concurrent reads;
compiles serialize per artifact; errors use the standard MCTX contract
with HTTP status codes. `--read-only` (the Docker default) disables
write endpoints for retrieval-only deployments.

**Acceptance:** full create → index → retrieve → expand → verify flow
works over HTTP (tested); authentication is a deployment responsibility
(front with gateway/IdP — documented in SECURITY.md).

---

## UC-14 — Containerized read-only retrieval

**Actor:** platform engineer deploying a retrieval endpoint.

```bash
docker build -t mctx .
docker run -p 8000:8000 -v $(pwd)/artifacts:/data mctx /data
```

**What happens:** the image serves the HTTP API as an unprivileged user,
read-only by default; artifacts are mounted from the host.

**Acceptance:** `/v1/health` responds; write endpoints return
`MCTX_POLICY_BLOCKED` (403).

---

## Future use cases (on the roadmap, not yet implemented)

- PDF/DOCX/XLSX evidence extraction with page/sheet/range locators.
- PostgreSQL schema introspection (`schema-exploration` profile is already
  defined).
- Optional vector/hybrid retrieval and LLM-generated summaries (all
  derived data is already provenance-tracked via the derivations table).
- Team server with OIDC identity and per-tenant artifact isolation.
