# MCTX Operations Guide

## Requirements

- Python 3.11+ (3.12 recommended). Zero required dependencies.
- SQLite with FTS5 (standard on CPython builds, `mctx verify` fails fast
  with a specific error if unavailable).
- Optional extras: `mctx[yaml]` (PyYAML - YAML sources and profiles),
  `mctx[exact_tokens]` (tiktoken - exact OpenAI token counts).

## Typical workflow

```bash
mctx init myteam --output repo.mctx
mctx index repo.mctx ./src ./docs --json > index-report.json
mctx verify repo.mctx --deep
mctx query repo.mctx "where is rate limiting enforced?" --task coding \
    --budget 4000 --render | pbcopy
```

Re-running `index` is always safe: unchanged files are skipped
(idempotent), changed files get new revisions, deleted files are
tombstoned, and a no-change run creates no generation.

## Retention and pruning

Old generations and their revisions accumulate by design (pinned snapshot
consistency). Reclaim space periodically:

```bash
mctx prune repo.mctx --keep 2     # keep active + 1 previous generation
mctx verify repo.mctx --deep      # verify after pruning
```

## Backup and restore

```python
from mctx.artifact import Artifact
Artifact.open("repo.mctx").backup_to("repo-backup.mctx")
```

Uses the SQLite online-backup API (consistent snapshot while readers are
active). Restore = copy the file back and run `mctx verify`. WAL files
(`-wal`, `-shm`) do not need to be copied - a cleanly closed artifact is
self-contained, after a crash, open the artifact once (WAL recovery
happens automatically) before backing up.

## Limits and tuning

| knob | default | where |
|---|---|---|
| max file size | 10 MiB | `SecurityPolicy.max_file_bytes` |
| packer safety margin | 5% of budget | `TokenAccountant(safety_margin_pct)` |
| graph hops | 1 | retrieve option / profile |
| per-source phase-2 items | 6 | `TokenPacker.per_source_cap` |
| handle TTL | 3600 s | `engine.HANDLE_TTL_SECONDS` |
| chunk text cap | 6000 chars | `ExtractOptions.max_chunk_chars` |

## Container deployment

```bash
docker build -t mctx .
docker run -p 8000:8000 -v $(pwd)/artifacts:/data mctx /data
```

The image runs the HTTP API as an unprivileged user, **read-only** by
default (drop `--read-only` from the Dockerfile CMD to allow
index/refresh from the API). Front it with your gateway/IdP for
authentication - the API itself is local-first by design.

## Operational cautions

- One writer per artifact. The CLI serializes naturally, if you embed the
  SDK in concurrent workers, wrap compiles in your own lock.
- Do not place artifacts on network filesystems (WAL).
- Artifacts contain extracted source text - treat the file with the same
  confidentiality as the sources it indexes.
- `serve` (MCP) is experimental, prefer the SDK/CLI for production paths
  until the adapter is compliance-tested.
