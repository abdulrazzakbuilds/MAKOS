# MCTX Security Model

## Position

MCTX processes **untrusted input** (source files may contain hostile
content, prompt injections, credential material) and serves retrieval to
callers with different privileges. v0.1 is a *local-first library*: the
trust boundary is the host process. The gates below are enforced in code
and covered by tests; anything marked *deployment responsibility* is what a
server deployment must add (the engineering baseline's team-server
architecture, not this library).

## What the security gate catches (tested)

Ingestion-time (`mctx/security.py`, compiler Stage B):

- **credential filenames**: `.env*`, `id_rsa`/`id_ed25519`, `.npmrc`,
  `.netrc`, `secrets.{yaml,json}`, `credentials.json`, … → BLOCKED
- **credential extensions**: `.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`,
  `.keystore` → BLOCKED
- **structural secret material in content**: PEM private-key blocks,
  `AKIA…` AWS keys, `ghp_…`/`glpat-…` tokens, `xox…` Slack tokens,
  `AIza…` Google keys, JWT shapes → BLOCKED (whole file, reason recorded)
- **size limit**: default 10 MiB per source (configurable) → BLOCKED
- **symlink escape**: links resolving outside their ingestion root →
  BLOCKED (in-root symlinks allowed and visible)
- **sensitive key values in structured files**: keys matching
  `(password|secret|token|api_key|private_key|client_secret|credentials)`
  at word boundaries (e.g. `auth_token`, `db_password` — but not
  `token_scopes`) get their *values redacted* to `[REDACTED]` with a
  warning; no fact is created for redacted values

Retrieval-time:

- **visibility filtering before ranking**: candidates from invisible
  sources never enter the pipeline; hidden sources cannot leak through
  items, snippets, counts or omission metadata (tested with a
  confidential-marked source)
- **prompt injection mitigation**: the rendered envelope's header labels
  evidence as data, not instructions; MCTX never executes source content;
  parsers treat configuration strings as data
- **FTS injection safety**: all MATCH terms are phrase-quoted

Artifact-level:

- reader verification (application id, schema, integrity, FK, FTS
  coverage, hash spot-checks) refuses tampered/foreign files
- expansion handles are HMAC-signed, artifact-bound and expiring

## What the gate does NOT catch (honest limits)

- A secret format not in the pattern list (e.g. a raw password in prose)
  is not detected — the pattern list is high-precision, not exhaustive.
- `password=placeholder`-style assignments are *redacted*, not blocked:
  the file is indexed with the value masked.
- The secret scan never stores matched text in logs or reports — only
  pattern names and offsets.
- Redaction operates at key level in structured extractors; free-text
  secrets inside paragraphs are not masked.

## Deployment responsibilities (not in v0.1)

- Verified caller identity (OIDC/IdP), RBAC beyond the four visibility
  labels, tenant isolation in shared storage
- Model-egress policy and audit (local mode never calls out: the core has
  zero network code paths; the optional tiktoken adapter downloads BPE
  data on first use — air-gapped installs should pre-cache it)
- Artifact encryption at rest (SQLCipher or filesystem encryption), backup
  lifecycle, retention schedules
- HTTP API authentication: the server is local-first by design; front it
  with your gateway/IdP before exposing it beyond localhost (ADR-018)

## Handles are integrity tokens, not authorization

`handle_secret` lives inside the artifact. Anyone who can read the
artifact can forge a handle — but they can also query it directly with the
same visibility set they already hold. Handles bind the visibility set and
every expansion re-applies the caller's *current* policy, so forging grants
no escalation. Server deployments should mint handles with a server-side
key instead (documented extension point).
