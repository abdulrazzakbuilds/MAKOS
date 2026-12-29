"""MCTX command line interface (FR-INT-001).

Commands: init, index (compile/refresh), query, expand, inspect, stats,
verify, prune, profile-validate, serve (experimental MCP stdio).

Contract: every command supports ``--json`` machine-readable output and a
meaningful exit code: 0 success, 1 operational error, 2 usage error,
3 verification failed, 4 insufficient evidence in strict mode.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .errors import MCTXError


def _print_json(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _fail(exc: Exception, code: int = 1) -> int:
    payload = exc.to_dict() if isinstance(exc, MCTXError) else {
        "code": "MCTX_INTERNAL_ERROR", "message": str(exc),
        "retryable": False,
    }
    _print_json({"error": payload})
    return code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mctx",
        description="MCTX - source-traceable context compilation and"
                    " retrieval (.mctx artifacts)",
    )
    parser.add_argument("--version", action="version",
                        version=f"mctx {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a new .mctx artifact")
    p.add_argument("workspace", help="workspace name")
    p.add_argument("--output", "-o", required=True, help="artifact path")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("index", help="compile/refresh sources into the"
                                     " artifact (incremental); uses stored"
                                     " roots when none are given")
    p.add_argument("artifact")
    p.add_argument("roots", nargs="*", help="source root directories"
                                            " (default: stored roots)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--ignore", action="append", default=[],
                   help="extra ignore pattern (repeatable)")

    p = sub.add_parser("query", help="retrieve a budgeted context bundle")
    p.add_argument("artifact")
    p.add_argument("query_string")
    p.add_argument("--budget", type=int, default=6000)
    p.add_argument("--task", default="general")
    p.add_argument("--detail", default="evidence",
                   choices=["map", "structure", "evidence"])
    p.add_argument("--hops", type=int, default=1)
    p.add_argument("--profile", help="profile file (yaml/json)")
    p.add_argument("--render", action="store_true",
                   help="print the model-ready envelope instead of JSON")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("expand", help="expand a previous result handle")
    p.add_argument("artifact")
    p.add_argument("handle")
    p.add_argument("--budget", type=int, default=2000)
    p.add_argument("--render", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("inspect", help="artifact metadata")
    p.add_argument("artifact")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("stats", help="counts, freshness, size")
    p.add_argument("artifact")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("verify", help="integrity verification")
    p.add_argument("artifact")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("prune", help="drop old generations (retention)")
    p.add_argument("artifact")
    p.add_argument("--keep", type=int, default=2,
                   help="generations to retain (default 2)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("profile-validate", help="validate a context profile")
    p.add_argument("profile_path")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("serve", help="experimental MCP server over stdio")
    p.add_argument("artifact")
    p.add_argument("--allow-refresh", action="store_true",
                   help="expose the separately-permissioned mctx_refresh"
                        " tool (indexing is not model-callable by default)")

    p = sub.add_parser("add", help="register source roots in the artifact")
    p.add_argument("artifact")
    p.add_argument("roots", nargs="+", help="source root directories")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("pack", help="retrieve and write a model-ready"
                                    " context envelope to a file")
    p.add_argument("artifact")
    p.add_argument("query_string")
    p.add_argument("--budget", type=int, default=6000)
    p.add_argument("--task", default="general")
    p.add_argument("--profile", help="profile file (yaml/json)")
    p.add_argument("--output", "-o", required=True,
                   help="output file for the envelope text")
    p.add_argument("--json", action="store_true",
                   help="write the full bundle JSON instead")

    p = sub.add_parser("diff", help="compare two index generations")
    p.add_argument("artifact")
    p.add_argument("--against", default=None,
                   help="older generation id (default: previous generation)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("serve-http", help="HTTP API server (FastAPI;")
    p.add_argument("artifacts", nargs="*",
                   help="artifact files or directories to register")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--read-only", action="store_true",
                   help="disable index/refresh endpoints")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except MCTXError as exc:
        return _fail(exc)
    except FileNotFoundError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc)


def _dispatch(args: argparse.Namespace) -> int:
    from .profiles import load_profile
    from .sdk import MCTXClient

    if args.command == "init":
        if Path(args.output).exists():
            print(f"error: file already exists: {args.output}",
                  file=sys.stderr)
            return 1
        client = MCTXClient(args.output)
        client.create_workspace(args.workspace)
        meta = client.inspect()
        client.close()
        if args.json:
            _print_json({"created": args.output, "artifact_id":
                         meta["artifact_id"], "workspace": args.workspace})
        else:
            print(f"created {args.output} (artifact {meta['artifact_id']})")
        return 0

    if args.command == "index":
        client = MCTXClient(args.artifact)
        report = client.compile(args.roots or None,
                                extra_ignore=args.ignore or None)
        client.close()
        if args.json:
            _print_json(report.to_dict())
        else:
            counts = report.counts()
            suffix = " (new)" if report.created_generation else " (reused)"
            print(f"generation: {report.generation_id}{suffix}")
            print(f"sources: {counts}")
            if report.git:
                print(f"git: {report.git.get('branch')} @ "
                      f"{str(report.git.get('commit'))[:8]}"
                      f" (dirty={report.git.get('dirty_count')})")
            for r in report.results:
                if r.status in ("blocked", "unsupported", "failed"):
                    print(f"  {r.status}: {r.path} - {r.reason}")
        return 0

    if args.command == "query":
        client = MCTXClient(args.artifact)
        profile = None
        if args.profile:
            profile = load_profile(args.profile)
        result = client.retrieve(
            args.query_string,
            task_type=args.task,
            token_budget=args.budget,
            detail_level=args.detail,
            max_graph_hops=args.hops,
            profile=profile,
        )
        client.close()
        if args.render:
            print(result.render())
            return 0
        # machine-readable JSON is the default output for query results
        _print_json(result.to_dict())
        return 0

    if args.command == "expand":
        client = MCTXClient(args.artifact)
        result = client.expand(args.handle, args.budget)
        client.close()
        if args.render:
            print(result.render())
            return 0
        _print_json(result.to_dict())
        return 0

    if args.command == "inspect":
        client = MCTXClient(args.artifact)
        meta = client.inspect()
        client.close()
        if args.json:
            _print_json(meta)
        else:
            for key in sorted(meta):
                print(f"{key}: {meta[key]}")
        return 0

    if args.command == "stats":
        client = MCTXClient(args.artifact)
        stats = client.stats()
        client.close()
        if args.json:
            _print_json(stats)
        else:
            _print_json(stats)
        return 0

    if args.command == "verify":
        from .verify import verify_artifact
        report = verify_artifact(args.artifact, deep=args.deep)
        if args.json:
            _print_json(report)
        else:
            for c in report["checks"]:
                mark = "ok" if c["ok"] else "FAIL"
                print(f"[{mark}] {c['check']} {c['detail']}".rstrip())
        return 0 if report["ok"] else 3

    if args.command == "prune":
        from .artifact import Artifact
        from .compiler import Compiler
        art = Artifact.open(args.artifact)
        result = Compiler(art).prune(keep_generations=args.keep)
        art.close()
        if args.json:
            _print_json(result)
        else:
            print(result)
        return 0

    if args.command == "profile-validate":
        profile = load_profile(args.profile_path)
        if args.json:
            _print_json({"valid": True, **profile.to_json()})
        else:
            print(f"ok: {profile.profile_id} v{profile.version}"
                  f" ({profile.name})")
        return 0

    if args.command == "serve":
        from .mcp_server import serve_stdio
        serve_stdio(args.artifact, allow_refresh=args.allow_refresh)
        return 0

    if args.command == "add":
        client = MCTXClient(args.artifact)
        stored = client.add_roots(args.roots)
        client.close()
        if args.json:
            _print_json({"source_roots": stored})
        else:
            for root in stored:
                print(root)
        return 0

    if args.command == "pack":
        client = MCTXClient(args.artifact)
        profile = None
        if args.profile:
            profile = load_profile(args.profile)
        result = client.retrieve(args.query_string,
                                 task_type=args.task,
                                 token_budget=args.budget,
                                 profile=profile)
        client.close()
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        if args.json:
            output.write_text(json.dumps(result.to_dict(), indent=2,
                                         ensure_ascii=False),
                              encoding="utf-8")
        else:
            output.write_text(result.render(), encoding="utf-8")
        print(f"wrote {output} ({result.token_accounting['used']} tokens,"
              f" status={result.status}, {len(result.items)} items)")
        return 0

    if args.command == "diff":
        from .artifact import Artifact
        art = Artifact.open(args.artifact, readonly=True)
        conn = art._conn
        active = art.active_generation_id
        if args.against:
            older = args.against
        else:
            row = conn.execute(
                "SELECT generation_id FROM index_generations"
                " WHERE status='retired' ORDER BY committed_at DESC"
                " LIMIT 1").fetchone()
            older = row[0] if row else None
        if not older:
            if args.json:
                _print_json({"error": "no previous generation to diff"
                             " against"})
            else:
                print("no previous generation to diff against")
            art.close()
            return 1

        def members(gen):
            return {r[0]: r[1] for r in conn.execute(
                "SELECT source_id, source_revision_id FROM"
                " generation_members WHERE generation_id=?", (gen,))}

        old_m, new_m = members(older), members(active)
        uri = {r[0]: r[1] for r in conn.execute(
            "SELECT source_id, logical_uri FROM sources")}
        added = sorted(uri[s] for s in new_m.keys() - old_m.keys())
        removed = sorted(uri[s] for s in old_m.keys() - new_m.keys())
        revised = sorted(uri[s] for s in new_m.keys() & old_m.keys()
                         if new_m[s] != old_m[s])
        unchanged = len(new_m.keys() & old_m.keys()) - len(revised)
        art.close()
        payload = {"from_generation": older, "to_generation": active,
                   "sources_added": added, "sources_removed": removed,
                   "sources_revised": revised,
                   "sources_unchanged": unchanged}
        if args.json:
            _print_json(payload)
        else:
            print(f"{older} -> {active}")
            print(f"  added:     {len(added)}")
            for u in added:
                print(f"    + {u}")
            print(f"  removed:   {len(removed)}")
            for u in removed:
                print(f"    - {u}")
            print(f"  revised:   {len(revised)}")
            for u in revised:
                print(f"    ~ {u}")
            print(f"  unchanged: {unchanged}")
        return 0

    if args.command == "serve-http":
        from .server import main as serve_http_main
        argv = [str(a) for a in args.artifacts]
        argv += ["--host", args.host, "--port", str(args.port)]
        if args.read_only:
            argv.append("--read-only")
        return serve_http_main(argv)

    parser_error("unknown command")
    return 2


def parser_error(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
