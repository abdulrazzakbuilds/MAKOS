# MAKOS — MCTX (`.mctx`) File Extension & Context Intelligence Engine

[![CI](https://github.com/abdulrazzakbuilds/MAKOS/actions/workflows/ci.yml/badge.svg)](https://github.com/abdulrazzakbuilds/MAKOS/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml) [![Release](https://img.shields.io/badge/release-v0.1.1-green.svg)](https://github.com/abdulrazzakbuilds/MAKOS/releases/tag/v0.1.1)

**MCTX** (**M**AKOS **C**on**t**e**x**t Intelligence) is the **`.mctx` file extension, compiler, and retrieval engine** for **MAKOS** (Multi-Agent Knowledge Operating System).

> *Companion repository: [MAKOS-Super-RAG](https://github.com/abdulrazzakbuilds/MAKOS-Super-RAG) (coordinated hybrid retrieval, Spider web acquisition, hash versioning, and standalone OctopusX reasoning adapter).*

Instead of dumping an entire codebase or document folder into an AI model's context window on every prompt — or relying on lossy fixed-size chunking — MCTX compiles heterogeneous source files (code, docs, configuration, structured data) into a portable, verifiable **`.mctx` SQLite artifact** once. For every task, it retrieves the *smallest sufficient set of exact evidence* within a strict token budget, with full provenance back to the original file, revision, line range, and SHA-256 hash.

```text
  sources            compile once           .mctx artifact          retrieve per task        budgeted evidence bundle
  (code, docs,   ───────────────────────▶  (SQLite + FTS5,     ──────────────────────────▶  (exact source text,
   config, data)    security gate +         atomic generations,     hybrid search +          locators, hashes,
                    AST/structural IR       UUIDv5 identity)        graph + packer           omissions, handle)
```

---

## What Is the `.mctx` File Extension?

A **`.mctx`** file is a **self-contained standard SQLite database** (not a ZIP archive or raw JSON blob) identified at the binary header level:

| Property | Value |
|---|---|
| Magic application ID | `PRAGMA application_id = 1296258136` (ASCII `MCTX`, `0x4D435458`) |
| Schema version | `PRAGMA user_version = 10000` (format `1.0.0`) |
| Concurrency mode | `WAL` (concurrent readers + one atomic writer) |
| Artifact mode (v0.1) | `workspace-index` (stores extracted structure, text, locators, hashes, and indexes while keeping original files authoritative in place) |
| Identity scheme | Deterministic UUIDv5 recipes (frozen namespace `8f14e45f-ceea-4b6b-9a1b-2b0a6a5d3f11`) + SHA-256 content hashes |
| Write safety | Single `BEGIN IMMEDIATE` transaction flipping `active_generation_id` — a crash mid-compile never corrupts the active generation |

See [docs/FORMAT_SPEC.md](docs/FORMAT_SPEC.md) for the complete physical schema, tables, generation lifecycle, and reader verification algorithm.

---

## Why MCTX Exists (Core Design Invariants)

Every invariant below is enforced in code and covered by the test suite:

1. **Originals stay authoritative:** derived text and indexes never overwrite or replace source files.
2. **Traceability is mandatory:** every retrieved item carries `source_id`, `source_revision_id`, `chunk_id`, `content_sha256`, and a validated structured `locator` (path, line range, heading path, symbol name, JSON/YAML/TOML path, or CSV range).
3. **Authorization runs before ranking:** visibility filters (`public`, `workspace`, `restricted`, `confidential`) run before candidates enter ranking — hidden sources cannot leak through items, snippets, counts, or omission reports.
4. **Honest token accounting:** every token count declares its counting method (`estimated` vs `exact_tokenizer`) and covers the **complete serialized envelope** (headers, fences, metadata, omissions footer).
5. **Atomic index generations:** readers see one immutable committed generation (`active_generation_id`); failed or interrupted compiles roll back cleanly.
6. **Honest insufficiency:** when a corpus cannot ground a query, MCTX returns `insufficient` instead of padding the prompt with unrelated filler.
7. **Evidence is untrusted data:** rendered envelopes explicitly label retrieved content as untrusted data to help mitigate prompt injection.

---

## Architecture Overview

```text
                       ┌───────────────────────────────────────────┐
                       │          Interfaces (src/mctx/)           │
                       │  CLI · Python SDK · HTTP API · MCP stdio  │
                       └─────────────────────┬─────────────────────┘
                                             │
                 ┌───────────────────────────┴───────────────────────────┐
                 ▼                                                       ▼
   ┌────────────────────────────┐                         ┌─────────────────────────────┐
   │     Compiler Pipeline      │                         │     Retrieval Pipeline      │
   │  1. Discover & ignore      │                         │  1. Authorize + pin gen     │
   │  2. Security gate          │                         │  2. Normalize query         │
   │  3. Fingerprint (SHA-256)  │                         │  3. Exact / FTS5 / Struct   │
   │  4. Extract -> canonical IR│                         │  4. RRF + coverage ranking  │
   │  5. Validate IR            │                         │  5. Overlap collapse        │
   │  6. Atomic WAL commit      │                         │  6. Bounded graph expansion │
   └─────────────┬──────────────┘                         │  7. Budget packer + status  │
                 │                                        └──────────────▲──────────────┘
                 ▼                                                       │
   ┌─────────────────────────────────────────────────────────────────────┴──────────────┐
   │                        .mctx Artifact (SQLite + FTS5)                              │
   │  workspaces · sources · source_revisions · units · chunks · symbols · facts · edges│
   │  fts_chunks (with compound-identifier shadow) · index_generations · audit_events   │
   └────────────────────────────────────────────────────────────────────────────────────┘
```

### Supported Extractors (`src/mctx/extractors/`)

| Source Type | Implementation | Fidelity / Honesty Label |
|---|---|---|
| Python (`.py`) | Standard library `ast` parser | Exact structural units, symbols, signatures, docstrings, imports |
| TypeScript / JavaScript | Structural heuristic scanner | Labeled `parser_heuristic` with confidence `< 1.0` (tree-sitter upgrade path documented) |
| Markdown (`.md`) | Headings, tables, code fences, front matter | Exact section hierarchy & `heading_path` locators |
| JSON / TOML / YAML\* | Structured key/path extractors | Validated `json_path` / `toml_path` / `yaml_path` locators + key-level secret redaction |
| CSV | Row/range extractor | `csv_range` locators |
| Plain text | Paragraph/section extractor | Exact line-range locators |
| Git metadata | Branch, commit, dirty-count snapshot | Recorded in artifact metadata (`mctx_meta`) |

*\*YAML support requires the optional `mctx[yaml]` extra (`PyYAML`). The core engine has **zero required third-party dependencies** — Python 3.11+ standard library only.*

### Hybrid Retrieval & Budget Packing (`src/mctx/retrieval/`)

- **Three deterministic channels:** exact (symbol/qualified-name/path), lexical (FTS5 BM25 with a compound-identifier shadow index so words inside `key_rotation_days` are searchable, while relational `chunks.text_content` preserves exact text), and structural (unit titles/qualified names).
- **Safe query parsing:** all FTS5 `MATCH` terms are phrase-quoted so user input cannot inject FTS operators.
- **Fusion & scoring:** Reciprocal Rank Fusion (`k = 60`) + stemmed term coverage + task/source-kind affinity + shape bonuses (default weights validated on the reference benchmark and overridable via context profiles).
- **Bounded graph expansion:** traverses allowlisted edges (`imports`, `references`, `tested_by`, `parent`) with hop decay (`0.5^hop`), cycle detection, fan-out caps, and per-node visibility checks.
- **Progressive detail levels:** `map` (outlines, imports, front matter), `structure` (+ signatures, keys, docstrings, tables), and `evidence` (exact bodies and rows).
- **Sufficiency states:** `sufficient`, `partial`, or `insufficient` — plus HMAC-SHA256-signed, expiring `expand_handle` tokens for progressive expansion (`expand()` re-applies the caller's current visibility policy).

### Security Gate (`src/mctx/security.py`)

- **Blocked filenames & extensions:** `.env*`, `id_rsa`/`id_ed25519`, `.npmrc`, `.netrc`, `secrets.{yaml,json}`, `credentials.json`, `.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`, `.keystore`.
- **Blocked secret material in content:** PEM private keys, AWS keys (`AKIA…`), GitHub/GitLab tokens (`ghp_…`, `glpat-…`), Slack tokens (`xox…`), Google keys (`AIza…`), and JWT-like tokens.
- **Value-level redaction:** structured keys matching sensitive patterns (`password`, `secret`, `token`, `api_key`, `private_key`, `client_secret`, `credentials`) are redacted to `[REDACTED]` with warnings.
- **Hard boundaries:** configurable per-file size limit (default 10 MiB) and symlink-escape rejection outside ingestion roots.

See [docs/SECURITY.md](docs/SECURITY.md) for the full threat model and honest limits.

---

## Honest Status (v0.1.1)

This is **v0.1.1 — a working MVP implementation of the MCTX v1.0.0 format specification** (includes Python 3.11 `os.walk` compatibility, per-request SQLite connections for thread-safe FastAPI HTTP serving, and accurate benchmark task counts).

**Implemented (102 tests across format, IR, extractors, compiler, retrieval, security, CLI, HTTP server, and traceability):**
- `.mctx` SQLite artifact format, atomic generations, deep verifier (`mctx verify --deep`), hot backup, pruning, and generation diffing.
- Deterministic UUIDv5 identity, SHA-256 hashing, idempotent incremental compilation, and tombstoning.
- Extractors listed above, hybrid retrieval pipeline, bounded graph expansion, token-budget packer, sufficiency states, and HMAC-signed expansion handles.
- Four interfaces: **CLI**, **Python SDK**, **HTTP API server** (`FastAPI` extra with OpenAPI docs at `/docs` + `Dockerfile`), and **experimental MCP stdio server** (`--allow-refresh` opt-in for writes).
- Reproducible benchmark runner comparing full-source dump, naive fixed-size chunking, and MCTX.

**Deliberately not implemented in v0.1.x:**
- PDF / DOCX / XLSX extractors
- Database introspection
- Embeddings / vector search (optional/future; schema placeholder exists)
- Full AST parser for TS/JS (currently heuristic, labeled `parser_heuristic`)
- Team/tenant control plane, built-in HTTP auth (deployment responsibility — front with your gateway/IdP; `--read-only` disables write endpoints), and `portable-bundle` embedded-blob export

---

## Benchmark Summary

Measured on the reproducible reference benchmark (`benchmark/run_benchmark.py`, 46 text sources = `examples/sample-workspace` + 8 synthetic distractor domains; 12 tasks = 10 labelled evidence tasks + 2 ungroundable distractor tasks `T9`/`T10`). Full per-task tables and limitations are in [benchmark/reports/REPORT.md](benchmark/reports/REPORT.md):

| Metric | Full-Source Dump (A) | Naive 800/100 Chunks + BM25 (B) | MCTX (C) |
|---|---|---|---|
| Total input tokens (`estimated`) | 102,769 | 26,898 | **15,638** |
| Token reduction vs A | — | 73.8% | **84.8%** |
| Token reduction vs B | — | — | **41.9%** |
| Average evidence recall (labelled) | 1.00 | 0.95 | **1.00** |
| Distractor tasks (`T9`, `T10`) | ~8,560 tokens each | ~1,975 tokens each | **honest `insufficient` (~148 tokens each)** |
| Corpus compile time (46 files) | — | — | **0.12 s** |

Reproduce locally:

```bash
python benchmark/run_benchmark.py --output benchmark/reports/REPORT.md
```

*Honest note: this is a small synthetic/sample reference corpus using the built-in conservative token estimator (`estimated`), not a universal benchmark across all repositories or provider tokenizers.*

---

## Installation

### From the `v0.1.1` GitHub Release wheel (recommended)

Download `mctx-0.1.1-py3-none-any.whl` from the [v0.1.1 Release](https://github.com/abdulrazzakbuilds/MAKOS/releases/tag/v0.1.1), then install:

```bash
pip install mctx-0.1.1-py3-none-any.whl
```

### From source (editable)

```bash
git clone https://github.com/abdulrazzakbuilds/MAKOS.git
cd MAKOS
pip install -e .                  # zero-dependency core (Python 3.11+ stdlib)
pip install -e ".[yaml]"          # + YAML sources & context profiles (PyYAML)
pip install -e ".[exact_tokens]"  # + exact OpenAI token counting (tiktoken)
pip install -e ".[server]"        # + HTTP API server (FastAPI + uvicorn)
pip install -e ".[dev]"           # + pytest & all extras
```

---

## Quick Start

### CLI

```bash
mctx init acme --output workspace.mctx
mctx index workspace.mctx ./my-project ./docs
mctx query workspace.mctx "How does token validation work?" \
    --task coding --budget 4000 --render
mctx pack workspace.mctx "How does token validation work?" \
    --output bundle.txt --budget 4000 --task coding
mctx stats workspace.mctx
mctx verify workspace.mctx --deep
```

Other CLI commands: `add`, `expand`, `diff`, `inspect`, `prune`, `profile-validate`, `serve`, `serve-http`. Exit codes: `0` success, `1` operational error, `2` usage error, `3` verification failed.

### Python SDK

```python
from mctx import MCTXClient

client = MCTXClient("workspace.mctx")
client.create_workspace("acme")          # once
client.compile(["./my-project", "./docs"])

result = client.retrieve(
    "How does token validation work?",
    task_type="coding",
    token_budget=4000,
)
print(result.status)                     # sufficient | partial | insufficient
print(result.token_accounting["used"], "/", result.token_accounting["budget"])
for item in result.items:
    print(item["title"], item["locator"])
print(result.render())                   # exact token-counted envelope

expanded = client.expand(result.expand_handle, additional_budget=2000)
```

### HTTP API Server (Docker or Local)

```bash
pip install -e ".[server]"
mctx serve-http workspace.mctx --port 8000      # OpenAPI docs at /docs

# Or via Docker (read-only by default):
docker build -t mctx .
docker run -p 8000:8000 -v $(pwd)/artifacts:/data mctx /data
```

See [docs/API_SPEC.md](docs/API_SPEC.md) for all `/v1/artifacts/...` endpoints and the structured error contract.

### Experimental MCP Server (stdio)

```bash
mctx serve workspace.mctx                    # read-only tools over JSON-RPC 2.0 stdio
mctx serve workspace.mctx --allow-refresh    # + permissioned mctx_refresh write tool
```

Exposes `mctx_inspect`, `mctx_search`, `mctx_retrieve`, `mctx_expand`, `mctx_read_source`, and (only with `--allow-refresh`) `mctx_refresh`. Deletion and egress controls are never model-callable.

---

## Documentation

| Document | Contents |
|---|---|
| [docs/USE_CASES.md](docs/USE_CASES.md) | Twelve runnable usage scenarios |
| [docs/FORMAT_SPEC.md](docs/FORMAT_SPEC.md) | `.mctx` v1 physical format, schema, identity recipes, generations |
| [docs/IR_SPEC.md](docs/IR_SPEC.md) | Canonical extraction IR contract |
| [docs/EXTRACTOR_SDK.md](docs/EXTRACTOR_SDK.md) | Writing and registering custom extractors |
| [docs/RETRIEVAL_SPEC.md](docs/RETRIEVAL_SPEC.md) | Channels, RRF ranking, graph expansion, packer, sufficiency |
| [docs/API_SPEC.md](docs/API_SPEC.md) | SDK, CLI, HTTP API, and MCP contracts + error codes |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, security gate coverage, and honest limits |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Installation, backup, retention, operational limits |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Benchmark methodology and headline metrics |
| [docs/DECISIONS/](docs/DECISIONS/) | Architecture Decision Records (ADR-001 through ADR-018) |
| [benchmark/reports/REPORT.md](benchmark/reports/REPORT.md) | Full per-task benchmark results |

---

## Academic Paper & Citation

**"MCTX: Source-Traceable Context Compilation and Token-Budgeted Evidence Retrieval for Multi-Agent Knowledge Systems"** — available in IEEE conference format at [paper/paper.tex](paper/paper.tex) with the compiled PDF at [paper/paper.pdf](paper/paper.pdf). Please cite via [CITATION.cff](CITATION.cff) if you build on this work.

---

## Repository Layout

```text
src/mctx/            Core engine (format, compiler, extractors, retrieval, CLI, HTTP, MCP)
tests/               102 tests (compiler, core, extractors, format, retrieval, security/CLI, server, traceability)
docs/                Format, IR, retrieval, API, security, operations specs + ADRs
schemas/             JSON Schemas (IR, context profile, locator, context bundle)
examples/            Sample workspace (Acme API + adversarial fixture) & context profiles
benchmark/           Reproducible benchmark runner + generated report
paper/               Academic paper source (LaTeX) + compiled PDF
.github/workflows/   CI workflow (Python 3.11–3.13 core + dev extras & benchmark)
Dockerfile           Read-only-by-default HTTP API container image
```

---

## Testing Notes

Run the suite with:

```bash
python -m pytest tests/ -q
```

Verified on Windows (Python 3.14): 101 of 102 tests pass out of the box. The single skipped/failing test on unprivileged Windows is `tests/test_security_cli.py::test_symlink_escape_blocked`, which requires OS symlink creation privilege (Windows Developer Mode or an elevated prompt). Linux CI tests Python 3.11–3.13 core (zero extras) plus Python 3.12 with full extras and benchmark reproduction.

---

## Project Credits

MCTX (MAKOS Context Intelligence) is the context-intelligence layer of **MAKOS — the Multi-Agent Knowledge Operating System**, built as a final-year major academic project at **Mahatma Gandhi Institute of Science and Technology (MGIT)** and released for community use.

**The MAKOS team:**
1. Mohammed AbdulRazzak
2. Naga Jaideep Chowdary
3. Manas Gupta
4. Rathod Arthi

---

## License

MIT — see [LICENSE](LICENSE). Attribution and dependency notes are in [NOTICE](NOTICE).
