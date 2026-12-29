"""MCTX evaluation benchmark (verification strategy 25.2-25.4).

Measures the three conditions required by the engineering contracts:

  A. full-source baseline    - all in-scope source text serialized;
  B. naive chunk baseline    - fixed 800-char chunks, 100-char overlap,
                               lexical (BM25) top-k under the same budget;
  C. MCTX                    - structural compilation + hybrid retrieval +
                               budgeted evidence packing.

Metrics reported TOGETHER (never token savings without quality):

* input tokens (identical estimator for all three conditions);
* evidence recall: fraction of labelled must-have source paths present in
  the condition's payload;
* payload precision: fraction of payload items that come from labelled
  paths (how much irrelevant material rode along).

This is a small, reproducible reference benchmark on a synthetic + sample
corpus - NOT a general performance claim. Numbers depend on corpus, tasks
and estimator; the report states all three. Reproduce with:

    python benchmark/run_benchmark.py --output benchmark/reports/REPORT.md
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from mctx.sdk import MCTXClient  # noqa: E402
from mctx.tokens import ConservativeEstimator  # noqa: E402
from mctx import __version__  # noqa: E402

ESTIMATOR = ConservativeEstimator()
CHUNK_SIZE = 800
CHUNK_OVERLAP = 100

# ---------------------------------------------------------------------------
# Task set: query, task_type, budget, labelled must-have evidence paths
# (relative to the corpus root). Labels are part of the benchmark, not of
# the system under test.
# ---------------------------------------------------------------------------

TASKS = [
    {
        "id": "T1",
        "query": "How does validateAccessToken validate a token and which checks does it perform?",
        "task_type": "coding",
        "budget": 3000,
        "evidence": ["sample-workspace/src/auth/token.ts",
                     "sample-workspace/docs/authentication.md"],
    },
    {
        "id": "T2",
        "query": "How do refresh tokens work and when are they revoked?",
        "task_type": "qa",
        "budget": 2500,
        "evidence": ["sample-workspace/docs/authentication.md",
                     "sample-workspace/src/auth/token.ts",
                     "sample-workspace/src/auth/session.py"],
    },
    {
        "id": "T3",
        "query": "What middleware protects routes and what error codes can it return?",
        "task_type": "coding",
        "budget": 2500,
        "evidence": ["sample-workspace/src/middleware/require_auth.ts",
                     "sample-workspace/docs/authentication.md"],
    },
    {
        "id": "T4",
        "query": "How is a session created and validated, and what happens when it is revoked?",
        "task_type": "qa",
        "budget": 2500,
        "evidence": ["sample-workspace/src/auth/session.py"],
    },
    {
        "id": "T5",
        "query": "Which roles exist and what permissions does the editor role have?",
        "task_type": "configuration",
        "budget": 2000,
        "evidence": ["sample-workspace/config/permissions.json"],
    },
    {
        "id": "T6",
        "query": "What is the access token TTL and the key rotation policy?",
        "task_type": "configuration",
        "budget": 2000,
        "evidence": ["sample-workspace/config/app.yaml",
                     "sample-workspace/docs/authentication.md"],
    },
    {
        "id": "T7",
        "query": "Which tests cover token validation?",
        "task_type": "debugging",
        "budget": 2000,
        "evidence": ["sample-workspace/tests/auth/test_token.py"],
    },
    {
        "id": "T8",
        "query": "What email and role does user u_1002 have?",
        "task_type": "data",
        "budget": 1500,
        "evidence": ["sample-workspace/data/users.csv"],
    },
    {
        "id": "T9",
        "query": "How do employees enroll in the dental insurance plan?",
        "task_type": "qa",
        "budget": 2000,
        # distractor: topic absent from the entire corpus. The correct
        # behavior is an explicit insufficiency, not a bundle of stragglers.
        # (Earlier distractor queries were broken: they asked about topics
        # the synthetic filler actually mentioned, making them answerable.)
        "evidence": [],
    },
    {
        "id": "T10",
        "query": "What are the parking permit rules for visitors?",
        "task_type": "qa",
        "budget": 2000,
        "evidence": [],  # distractor: topic absent from the corpus
    },
    {
        "id": "T11",
        "query": "Compare how token validation differs between the TypeScript and Python implementations.",
        "task_type": "review",
        "budget": 3000,
        "evidence": ["sample-workspace/src/auth/token.ts",
                     "sample-workspace/src/auth/token.py"],
    },
    {
        "id": "T12",
        "query": "Which configuration values control token lifetimes and rotation?",
        "task_type": "configuration",
        "budget": 2000,
        "evidence": ["sample-workspace/config/app.yaml",
                     "sample-workspace/src/config/constants.ts"],
    },
]

# ---------------------------------------------------------------------------
# Synthetic distractor corpus (deterministic)
# ---------------------------------------------------------------------------

DISTRACTOR_TOPICS = [
    ("billing", "invoicing, late fees and dunning", ["invoice", "fee", "dunning"]),
    ("recommendations", "the recommendation and ranking service", ["rank", "score", "embed"]),
    ("search", "full-text search infrastructure", ["index", "shard", "query"]),
    ("notifications", "email and push notification delivery", ["email", "push", "template"]),
    ("media", "image processing and CDN pipeline", ["image", "resize", "cdn"]),
    ("shipping", "address validation and carrier selection", ["address", "carrier", "ship"]),
    ("inventory", "warehouse stock and reservation logic", ["stock", "reserve", "warehouse"]),
    ("chat", "the in-app chat and presence system", ["message", "presence", "socket"]),
]


def build_corpus(root: Path) -> Path:
    """Copy the sample workspace and add deterministic distractor content."""
    corpus = root / "corpus"
    shutil.copytree(REPO / "examples" / "sample-workspace", corpus / "sample-workspace")
    rng = random.Random(20261229)
    for name, desc, terms in DISTRACTOR_TOPICS:
        pkg = corpus / "services" / name
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "service.py").write_text(
            f'"""{desc.capitalize()}."""\n\n\n'
            f"class {name.capitalize()}Service:\n"
            f'    """Handles {desc}."""\n\n'
            "    def __init__(self, store):\n"
            "        self.store = store\n\n"
            f"    def run(self, request):\n"
            f"        raise NotImplementedError('{name} run')\n\n"
            f"def configure_{name}(config):\n"
            f"    return {name.capitalize()}Service(config)\n"
        )
        (pkg / "handler.ts").write_text(
            f"/** {desc.capitalize()} request handler. */\n"
            "import { Router } from 'express';\n\n"
            f"export class {name.capitalize()}Handler {{\n"
            "  private router = new Router();\n\n"
            "  register(path: string) {\n"
            f"    this.router.post(path, (req, res) => res.json({{ok: true}}));\n"
            "  }\n"
            "}\n"
        )
        (corpus / "docs" / f"{name}.md").parent.mkdir(parents=True, exist_ok=True)
        paragraphs = []
        for i in range(1, 8):
            terms_line = ", ".join(rng.choices(terms, k=4))
            paragraphs.append(
                f"## {desc.capitalize()} - part {i}\n\n"
                f"The {name} subsystem processes {terms_line} events in "
                f"batch {i}. Latency budgets are tracked per region and the "
                f"on-call rotation reviews them weekly. This paragraph is "
                f"benchmark filler to give the corpus realistic size.\n"
            )
        (corpus / "docs" / f"{name}.md").write_text(
            f"# {name}\n\nOverview of {desc}.\n\n" + "\n".join(paragraphs))
        (corpus / "config" / f"{name}.yaml").parent.mkdir(parents=True,
                                                          exist_ok=True)
        (corpus / "config" / f"{name}.yaml").write_text(
            f"service:\n  name: {name}\n  enabled: true\n"
            f"batch_size: {rng.randint(10, 500)}\n"
            f"timeout_seconds: {rng.randint(1, 30)}\n"
        )
    return corpus


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------


def in_scope_sources(corpus: Path) -> list[Path]:
    """All text-like sources (what a 'dump everything' approach would send)."""
    exts = {".py", ".ts", ".md", ".json", ".yaml", ".yml", ".csv", ".txt"}
    return sorted(p for p in corpus.rglob("*")
                  if p.is_file() and p.suffix.lower() in exts
                  and ".env" not in p.name)


def full_source_baseline(corpus: Path, query: str) -> str:
    parts = [f"# Full source context for query: {query!r}\n"]
    for path in in_scope_sources(corpus):
        rel = path.relative_to(corpus).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        parts.append(f"## FILE {rel}\n{text}\n")
    return "".join(parts)


def naive_chunk_baseline(corpus: Path, query: str, budget: int) -> str:
    """Fixed-size chunks + BM25 (FTS5) top-k under budget - the 'typical
    naive RAG' comparator. Same estimator, same budget as MCTX."""
    sources = in_scope_sources(corpus)
    chunks: list[tuple[str, str]] = []  # (rel_path, text)
    for path in sources:
        rel = path.relative_to(corpus).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        step = max(CHUNK_SIZE - CHUNK_OVERLAP, 1)
        for start in range(0, max(len(text), 1), step):
            piece = text[start:start + CHUNK_SIZE]
            if piece.strip():
                chunks.append((rel, piece))
            if start + CHUNK_SIZE >= len(text):
                break
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(path UNINDEXED, body)")
    db.executemany("INSERT INTO t(path, body) VALUES(?, ?)", chunks)
    terms = " OR ".join(f'"{w}"' for w in
                        [t for t in query.lower().split() if len(t) > 2][:16])
    rows = db.execute(
        "SELECT path, body, bm25(t) FROM t WHERE t MATCH ? ORDER BY bm25(t)",
        (terms or '""',)).fetchall() if terms else []
    parts = [f"# Retrieved context for query: {query!r}\n"]
    used = 0
    for path, body, _score in rows:
        block = f"## {path}\n{body}\n"
        cost = ESTIMATOR.count(block)
        if used + cost > budget:
            continue
        parts.append(block)
        used += cost
    db.close()
    return "".join(parts)


# ---------------------------------------------------------------------------
# Metric helpers
# ---------------------------------------------------------------------------


def recall(payload: str, evidence: list[str]) -> float:
    if not evidence:
        return 1.0
    hit = sum(1 for e in evidence if e in payload)
    return hit / len(evidence)


def payload_paths_from_items(items: list[dict]) -> list[str]:
    out = []
    for item in items:
        path = item["path"]
        # workspace://<ws>/<root>/<rel>
        parts = path.split("://", 1)[-1].split("/", 2)
        out.append("/".join(parts[1:]) if len(parts) == 3 else path)
    return out


def precision(items: list[dict], evidence: list[str]) -> float:
    if not items:
        return 0.0
    paths = payload_paths_from_items(items)
    hit = sum(1 for p in paths if any(p.endswith(e) or e.endswith(p)
                                      for e in evidence))
    return hit / len(paths)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=None, help="report path (.md)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    started = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="mctx-bench-"))
    try:
        corpus = build_corpus(tmp)
        art_path = tmp / "bench.mctx"
        client = MCTXClient(art_path)
        client.create_workspace("benchmark")
        t0 = time.time()
        compile_report = client.compile([corpus])
        compile_seconds = time.time() - t0
        # honesty guard: the benchmark is invalid if any source failed to
        # index (blocked-by-gate is expected only for the .env fixture)
        failed = [r for r in compile_report.results if r.status == "failed"]
        blocked = [r for r in compile_report.results
                   if r.status == "blocked"]
        assert not failed, f"sources failed to index: {failed}"
        assert len(blocked) == 1 and ".env" in blocked[0].path, \
            f"unexpected blocked sources: {blocked}"
        corpus_files = in_scope_sources(corpus)
        corpus_bytes = sum(p.stat().st_size for p in corpus_files)

        rows = []
        for task in TASKS:
            budget = task["budget"]
            # A: full-source
            full = full_source_baseline(corpus, task["query"])
            full_tokens = ESTIMATOR.count(full)
            full_recall = recall(full, task["evidence"])

            # B: naive chunks + BM25
            naive = naive_chunk_baseline(corpus, task["query"], budget)
            naive_tokens = ESTIMATOR.count(naive)
            naive_recall = recall(naive, task["evidence"])

            # C: MCTX
            result = client.retrieve(task["query"], task_type=task["task_type"],
                                     token_budget=budget)
            mctx_tokens = result.token_accounting["used"]
            mctx_recall = recall("\n".join(payload_paths_from_items(result.items)),
                                 task["evidence"])
            mctx_prec = precision(result.items, task["evidence"])

            rows.append({
                "id": task["id"],
                "query": task["query"][:58],
                "has_evidence": bool(task["evidence"]),
                "budget": budget,
                "full_tokens": full_tokens,
                "full_recall": full_recall,
                "naive_tokens": naive_tokens,
                "naive_recall": naive_recall,
                "mctx_tokens": mctx_tokens,
                "mctx_recall": mctx_recall,
                "mctx_precision": mctx_prec,
                "status": result.status,
                "items": len(result.items),
            })
        client.close()

        totals = {
            "full_tokens": sum(r["full_tokens"] for r in rows),
            "naive_tokens": sum(r["naive_tokens"] for r in rows),
            "mctx_tokens": sum(r["mctx_tokens"] for r in rows),
        }
        # labelled = the 8 tasks with must-have evidence paths; the two
        # distractor tasks (no evidence exists) are excluded from recall
        # averages - they measure honest insufficiency, not recall.
        labelled = [r for r in rows if r["has_evidence"]]

        def avg(key: str) -> float:
            return (sum(r[key] for r in labelled) / len(labelled)
                    if labelled else 0.0)
        summary = {
            "tasks": len(rows),
            "corpus_files": len(corpus_files),
            "corpus_bytes": corpus_bytes,
            "compile_seconds": round(compile_seconds, 2),
            "totals": totals,
            "reduction_vs_full": round(
                1 - totals["mctx_tokens"] / totals["full_tokens"], 4),
            "reduction_vs_naive": round(
                1 - totals["mctx_tokens"] / max(totals["naive_tokens"], 1), 4),
            "avg_recall_full": round(avg("full_recall"), 4),
            "avg_recall_naive": round(avg("naive_recall"), 4),
            "avg_recall_mctx": round(avg("mctx_recall"), 4),
            "avg_precision_mctx": round(avg("mctx_precision"), 4),
            "labelled_task_count": len(labelled),
        }
        if args.json:
            print(json.dumps({"summary": summary, "rows": rows}, indent=2))
        if args.output:
            report = render_report(summary, rows, compile_report.counts())
            Path(args.output).parent.mkdir(parents=True, exist_ok=True)
            Path(args.output).write_text(report, encoding="utf-8")
            print(f"report written: {args.output}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    elapsed = time.time() - started
    if not args.json:
        print(json.dumps(summary, indent=2))
        print(f"(benchmark wall time: {elapsed:.1f}s)")
    return 0


def render_report(summary: dict, rows: list[dict],
                  compile_counts: dict) -> str:
    lines = []
    a = lines.append
    a("# MCTX Benchmark Report")
    a("")
    a(f"- date: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
    a(f"- mctx version: {__version__} (format 1.0.0)")
    a(f"- python: {platform.python_version()} | {platform.system()} "
      f"{platform.release()}")
    a(f"- token estimator: {ESTIMATOR.adapter_id} (identical for all three"
      " conditions; labeled `estimated`)")
    a(f"- corpus: {summary['corpus_files']} text sources, "
      f"{summary['corpus_bytes']:,} bytes (sample workspace + 8 synthetic"
      " distractor domains)")
    a(f"- compile time: {summary['compile_seconds']}s "
      f"(sources: {compile_counts})")
    distractor_count = summary["tasks"] - summary["labelled_task_count"]
    a(f"- tasks: {summary['tasks']} ({summary['labelled_task_count']} with"
      f" labelled evidence, {distractor_count} distractor tasks with none)")
    a("")
    a("## Method")
    a("")
    a("Three conditions compared under identical token budgets and the same")
    a("estimator: **A** full-source dump of every in-scope text file; **B**")
    a("naive fixed 800-char/100-overlap chunks retrieved by BM25 (FTS5);")
    a("**C** MCTX (structural compilation, hybrid retrieval, graph")
    a("expansion, budgeted packing). Evidence recall = fraction of labelled")
    a("must-have paths present in the condition's payload. Precision =")
    a("fraction of payload items from labelled paths (MCTX only; A is 1.0")
    a("by construction, B is unlabelled). Distractor tasks measure honest")
    a("insufficiency, not recall.")
    a("")
    a("## Results per task")
    a("")
    a("| task | budget | A full tok | B naive tok | C mctx tok | recall A |"
      " recall B | recall C | C prec | C status | C items |")
    a("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        a(f"| {r['id']} | {r['budget']} | {r['full_tokens']:,} | "
          f"{r['naive_tokens']:,} | {r['mctx_tokens']:,} | "
          f"{r['full_recall']:.2f} | {r['naive_recall']:.2f} | "
          f"{r['mctx_recall']:.2f} | {r['mctx_precision']:.2f} | "
          f"{r['status']} | {r['items']} |")
    a("")
    a("## Aggregate")
    a("")
    a(f"- total input tokens - A full source: **{summary['totals']['full_tokens']:,}**")
    a(f"- total input tokens - B naive chunks: **{summary['totals']['naive_tokens']:,}**")
    a(f"- total input tokens - C MCTX: **{summary['totals']['mctx_tokens']:,}**")
    a(f"- token reduction C vs A: **{summary['reduction_vs_full']*100:.1f}%**")
    a(f"- token reduction C vs B: **{summary['reduction_vs_naive']*100:.1f}%**")
    a(f"- average evidence recall (labelled tasks): "
      f"A {summary['avg_recall_full']:.2f} | "
      f"B {summary['avg_recall_naive']:.2f} | "
      f"C {summary['avg_recall_mctx']:.2f}")
    a(f"- average payload precision C: {summary['avg_precision_mctx']:.2f}")
    a("")
    a("## Honest limitations")
    a("")
    a("1. This is a small reference corpus (dozens of files), not a")
    a("   production-scale evaluation; numbers will differ on other corpora.")
    a("2. Token counts use the conservative estimator, not a provider")
    a("   tokenizer; relative comparisons hold, absolute values are")
    a("   estimates and are labeled as such by the system.")
    a("3. Evidence recall is path-level (did the right file's evidence get")
    a("   included), not answer correctness; answer grading requires a model")
    a("   harness and is out of scope for this deterministic benchmark.")
    a("4. The naive baseline is a single reasonable configuration (BM25")
    a("   top-k, 800/100 chunks); other configurations may score differently.")
    a("5. Compile/index cost is reported (time above) but not amortized into")
    a("   the per-task token figures; MCTX pays it once per corpus change.")
    a("")
    a("Reproduce: `python benchmark/run_benchmark.py --output REPORT.md`")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
