"""Experimental MCP server over stdio (JSON-RPC 2.0 subset).

Implements the read-focused tool surface recommended by the architecture
(20.4), which quotes the MCP specification's tools model:

* ``mctx_inspect``   - safe metadata, capabilities, freshness;
* ``mctx_search``    - candidate discovery without large payloads;
* ``mctx_retrieve``  - budgeted context bundle;
* ``mctx_expand``    - more evidence under the same handle;
* ``mctx_read_source`` - exact stored chunk by id (authorized visibility);
* ``mctx_refresh`` - re-index changed sources, ONLY when the server is
  started with ``--allow-refresh`` (separately permissioned write tool,
  per the blueprint: "Keep write/refresh operations separately
  permissioned"). Without the flag the tool is absent from tools/list.

Deletion and egress control are never model-callable tools.

Status label: EXPERIMENTAL. This implements the core JSON-RPC handshake,
tools/list and tools/call of the MCP stdio transport. It has not been run
against the full MCP compliance suite; treat it as a thin adapter (ADR-008:
MCP is an adapter, never core storage semantics).

Protocol notes:
* requests and responses are newline-delimited JSON-RPC 2.0 on stdin/stdout;
* notifications (no ``id``) receive no response;
* unknown methods return ``-32601 Method not found``;
* tool errors return a structured content payload, not a JSON-RPC error,
  so agents can see the failure reason.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from .errors import MCTXError
from .sdk import MCTXClient

_TOOLS = [
    {
        "name": "mctx_inspect",
        "description": "Return safe artifact metadata: workspace, counts,"
                       " generation freshness and feature flags.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mctx_search",
        "description": "Candidate discovery: titles/paths/kinds matching a"
                       " query, WITHOUT large content payloads.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "mctx_retrieve",
        "description": "Retrieve a token-budgeted context bundle of exact"
                       " source evidence with provenance.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "token_budget": {"type": "integer", "default": 4000},
                "task_type": {"type": "string", "default": "general"},
                "detail_level": {"type": "string", "default": "evidence"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "mctx_expand",
        "description": "Expand a previous retrieval handle for more"
                       " evidence under the same query/generation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "handle": {"type": "string"},
                "additional_budget": {"type": "integer", "default": 2000},
            },
            "required": ["handle"],
        },
    },
    {
        "name": "mctx_read_source",
        "description": "Read one exact stored evidence chunk by chunk_id"
                       " (same visibility policy as retrieval).",
        "inputSchema": {
            "type": "object",
            "properties": {"chunk_id": {"type": "string"}},
            "required": ["chunk_id"],
        },
    },
]

_PROTOCOL_VERSION = "2025-06-18"

_REFRESH_TOOL = {
    "name": "mctx_refresh",
    "description": "Re-index changed sources (incremental). Write tool:"
                   " only available when the server runs with"
                   " --allow-refresh.",
    "inputSchema": {"type": "object", "properties": {}},
}


def serve_stdio(artifact_path: str, allow_refresh: bool = False) -> None:
    client = MCTXClient(artifact_path)
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _write(out, _error(None, -32700, "Parse error"))
            continue
        if "id" not in message:
            continue  # notification - no response
        method = message.get("method", "")
        msg_id = message.get("id")
        try:
            result = _handle(client, method, message.get("params") or {},
                             allow_refresh=allow_refresh)
            _write(out, {"jsonrpc": "2.0", "id": msg_id, "result": result})
        except MCTXError as exc:
            _write(out, _tool_error(msg_id, exc))
        except Exception as exc:  # noqa: BLE001
            _write(out, _error(msg_id, -32603,
                               f"Internal error: {type(exc).__name__}"))
    client.close()


def _handle(client: MCTXClient, method: str, params: dict[str, Any],
            allow_refresh: bool = False) -> Any:
    if method == "initialize":
        return {
            "protocolVersion": _PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "mctx", "version": "0.1.0",
                           "status": "experimental"},
        }
    if method == "tools/list":
        tools = list(_TOOLS)
        if allow_refresh:
            tools.append(_REFRESH_TOOL)
        return {"tools": tools}
    if method == "tools/call":
        name = params.get("name", "")
        if name == "mctx_refresh" and not allow_refresh:
            raise MCTXError(
                "mctx_refresh is not enabled on this server"
                " (start with --allow-refresh)")
        args = params.get("arguments") or {}
        return _call_tool(client, name, args)
    if method in ("ping",):
        return {}
    raise MCTXError(f"unknown MCP method: {method}")


def _call_tool(client: MCTXClient, name: str,
               args: dict[str, Any]) -> dict[str, Any]:
    if name == "mctx_inspect":
        meta = client.inspect()
        stats = client.stats()
        content = json.dumps(
            {"artifact_id": meta.get("artifact_id"),
             "workspace": meta.get("workspace_name"),
             "format_version": meta.get("format_version"),
             "counts": stats.get("counts"),
             "active_generation_id": stats.get("active_generation_id"),
             "updated_at": meta.get("updated_at"),
             "git": meta.get("git")},
            indent=2)
        return {"content": [{"type": "text", "text": content}],
                "isError": False}

    if name == "mctx_search":
        bundle = client.retrieve(args["query"], token_budget=1200,
                                 detail_level="structure")
        hits = [{"title": i["title"], "kind": i["kind"],
                 "path": i["path"], "locator": i["locator"],
                 "chunk_id": i["chunk_id"]}
                for i in bundle.items[: int(args.get("limit", 10))]]
        return {"content": [{"type": "text",
                             "text": json.dumps(hits, indent=2)}],
                "isError": False}

    if name == "mctx_retrieve":
        bundle = client.retrieve(
            args["query"],
            token_budget=int(args.get("token_budget", 4000)),
            task_type=args.get("task_type", "general"),
            detail_level=args.get("detail_level", "evidence"),
        )
        payload = {
            "status": bundle.status,
            "token_accounting": bundle.token_accounting,
            "expand_handle": bundle.expand_handle,
            "envelope": bundle.render(),
        }
        return {"content": [{"type": "text",
                             "text": json.dumps(payload, indent=2)}],
                "isError": False}

    if name == "mctx_expand":
        bundle = client.expand(args["handle"],
                               int(args.get("additional_budget", 2000)))
        payload = {"status": bundle.status,
                   "token_accounting": bundle.token_accounting,
                   "envelope": bundle.render()}
        return {"content": [{"type": "text",
                             "text": json.dumps(payload, indent=2)}],
                "isError": False}

    if name == "mctx_read_source":
        art = client.open(readonly=True)
        row = art._conn.execute(
            "SELECT c.chunk_id, c.text_content, c.locator_json,"
            " s.logical_uri, c.content_sha256 FROM chunks c"
            " JOIN source_revisions sr ON sr.source_revision_id ="
            " c.source_revision_id"
            " JOIN sources s ON s.source_id = sr.source_id"
            " WHERE c.chunk_id = ?", (args["chunk_id"],)).fetchone()
        if not row:
            raise MCTXError(f"chunk not found: {args['chunk_id']}")
        art.close()
        import json as _json
        content = _json.dumps(
            {"chunk_id": row[0], "content": row[1],
             "locator": _json.loads(row[2]), "source": row[3],
             "content_sha256": row[4]}, indent=2)
        return {"content": [{"type": "text", "text": content}],
                "isError": False}

    if name == "mctx_refresh":
        report = client.compile()   # stored roots; incremental
        content = json.dumps({
            "generation_id": report.generation_id,
            "created_generation": report.created_generation,
            "counts": report.counts(),
            "changed": [r.path for r in report.results
                        if r.status == "indexed"],
        }, indent=2)
        return {"content": [{"type": "text", "text": content}],
                "isError": False}

    raise MCTXError(f"unknown tool: {name}")


def _write(out, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, ensure_ascii=False) + "\n")
    out.flush()


def _error(msg_id, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def _tool_error(msg_id, exc: MCTXError) -> dict[str, Any]:
    # tool-level failures are results with isError, per MCP tools semantics
    return {
        "jsonrpc": "2.0", "id": msg_id,
        "result": {
            "content": [{"type": "text",
                         "text": json.dumps(exc.to_dict())}],
            "isError": True,
        },
    }
