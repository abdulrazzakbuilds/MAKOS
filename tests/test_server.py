"""HTTP API server, stored-roots, CLI add/pack/diff and MCP refresh tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mctx.sdk import MCTXClient

fastapi = pytest.importorskip(
    "fastapi", reason="HTTP API tests need the optional mctx[server] extra")
httpx = pytest.importorskip("httpx")


@pytest.fixture()
def api(sample_ws, tmp_path):
    from mctx.server import create_app
    from fastapi.testclient import TestClient

    app = create_app()
    client = TestClient(app)
    art_path = tmp_path / "api.mctx"
    resp = client.post("/v1/artifacts",
                       json={"path": str(art_path), "workspace": "api-test"})
    assert resp.status_code == 201, resp.text
    artifact_id = resp.json()["artifact_id"]
    resp = client.post(f"/v1/artifacts/{artifact_id}/index",
                       json={"roots": [str(sample_ws)]})
    assert resp.status_code == 200, resp.text
    return client, artifact_id


def test_api_full_retrieval_flow(api):
    client, artifact_id = api
    resp = client.post(f"/v1/artifacts/{artifact_id}/retrieve", json={
        "query": "validateAccessToken", "task_type": "coding",
        "token_budget": 2500})
    assert resp.status_code == 200
    bundle = resp.json()
    assert bundle["status"] in ("sufficient", "partial")
    assert bundle["items"]
    assert bundle["token_accounting"]["used"] <= 2500
    top = bundle["items"][0]
    assert top["title"] == "validateAccessToken"

    # expand round-trip through the API
    handle = bundle["expand_handle"]
    resp = client.post(f"/v1/artifacts/{artifact_id}/expand",
                       json={"handle": handle, "additional_budget": 1500})
    assert resp.status_code == 200
    assert resp.json()["token_accounting"]["budget"] == 1500


def test_api_stats_sources_chunk_verify(api):
    client, artifact_id = api
    resp = client.get(f"/v1/artifacts/{artifact_id}/stats")
    assert resp.status_code == 200
    assert resp.json()["counts"]["sources"] > 5

    resp = client.get(f"/v1/artifacts/{artifact_id}/sources")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] > 5
    first = body["sources"][0]

    # read a chunk via the API: fetch one id from a retrieval bundle
    bundle = client.post(f"/v1/artifacts/{artifact_id}/retrieve",
                         json={"query": "session", "token_budget": 1500}
                         ).json()
    chunk_id = bundle["items"][0]["chunk_id"]
    resp = client.get(f"/v1/artifacts/{artifact_id}/chunks/{chunk_id}")
    assert resp.status_code == 200
    chunk = resp.json()
    assert chunk["chunk_id"] == chunk_id
    assert chunk["locator"]["kind"]

    resp = client.post(f"/v1/artifacts/{artifact_id}/verify",
                       json={"deep": True})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_api_error_contract(api):
    client, _ = api
    # unknown artifact -> 400 with MCTX_INVALID_ARTIFACT error code
    resp = client.post("/v1/artifacts/mctx_nonexistent/retrieve",
                       json={"query": "x"})
    assert resp.status_code == 400
    error = resp.json()["detail"]["error"]
    assert error["code"] == "MCTX_INVALID_ARTIFACT"
    assert error["retryable"] is False

    # invalid body -> FastAPI validation (422)
    resp = client.post(f"/v1/artifacts/{api[1]}/retrieve",
                       json={"query": ""})
    assert resp.status_code == 422


def test_api_read_only_mode(sample_ws, tmp_path):
    from mctx.server import create_app
    from fastapi.testclient import TestClient

    app = create_app(allow_index=False)
    client = TestClient(app)
    resp = client.post("/v1/artifacts",
                       json={"path": str(tmp_path / "ro.mctx"),
                             "workspace": "ro"})
    artifact_id = resp.json()["artifact_id"]
    resp = client.post(f"/v1/artifacts/{artifact_id}/index",
                       json={"roots": [str(sample_ws)]})
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"]["code"] == "MCTX_POLICY_BLOCKED"


def test_sdk_stored_roots_workflow(tiny_ws, tmp_path):
    client = MCTXClient(tmp_path / "roots.mctx")
    client.create_workspace("roots")
    stored = client.add_roots([tiny_ws])
    assert stored == [str(tiny_ws)]
    assert client.roots() == [str(tiny_ws)]
    # compile with NO roots argument uses the stored roots
    report = client.compile()
    assert report.counts().get("indexed", 0) == 2
    # refresh (incremental) also uses stored roots
    report2 = client.refresh()
    assert report2.counts().get("unchanged", 0) == 2
    client.close()


def test_cli_add_pack_diff(tmp_path, sample_ws, capsys):
    import shutil
    from mctx.cli import main
    # work on a COPY: this test mutates sources, and the shared fixture
    # points at the repository's own example files
    ws_copy = tmp_path / "ws-copy"
    shutil.copytree(sample_ws, ws_copy)
    sample_ws = ws_copy
    art = tmp_path / "cli2.mctx"
    assert main(["init", "x", "--output", str(art), "--json"]) == 0
    capsys.readouterr()
    assert main(["add", str(art), str(sample_ws), "--json"]) == 0
    stored = json.loads(capsys.readouterr().out)["source_roots"]
    assert stored == [str(sample_ws)]

    # index with no roots (uses stored)
    assert main(["index", str(art), "--json"]) == 0
    counts = json.loads(capsys.readouterr().out)["counts"]
    assert counts.get("indexed", 0) > 5

    # pack writes the envelope
    out = tmp_path / "ctx.md"
    assert main(["pack", str(art), "validateAccessToken",
                 "--task", "coding", "--budget", "2000",
                 "--output", str(out)]) == 0
    envelope = out.read_text()
    assert envelope.startswith("# MCTX Context Bundle")
    assert "validateAccessToken" in envelope

    # pack --json writes the full bundle
    out2 = tmp_path / "ctx.json"
    assert main(["pack", str(art), "session", "--budget", "1500",
                 "--output", str(out2), "--json"]) == 0
    bundle = json.loads(out2.read_text())
    assert bundle["items"]

    # diff: change a file, reindex, diff shows the revision
    (sample_ws / "docs" / "authentication.md").write_text(
        "# Changed\n\nNew content for diff test.\n")
    assert main(["index", str(art), "--json"]) == 0
    capsys.readouterr()
    assert main(["diff", str(art), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sources_revised"], payload
    assert any("authentication.md" in u for u in payload["sources_revised"])


def test_mcp_refresh_tool_permissioning(sample_ws, tmp_path):
    from mctx.mcp_server import _handle
    from mctx.sdk import MCTXClient
    from mctx.errors import MCTXError

    client = MCTXClient(tmp_path / "mcp.mctx")
    client.create_workspace("mcp")
    client.add_roots([sample_ws])
    client.compile()

    # without the flag: tool absent, call rejected
    tools = _handle(client, "tools/list", {})["tools"]
    assert "mctx_refresh" not in {t["name"] for t in tools}
    with pytest.raises(MCTXError):
        _handle(client, "tools/call",
                {"name": "mctx_refresh", "arguments": {}})

    # with the flag: listed and callable
    tools = _handle(client, "tools/list", {}, allow_refresh=True)["tools"]
    assert "mctx_refresh" in {t["name"] for t in tools}
    result = _handle(client, "tools/call",
                     {"name": "mctx_refresh", "arguments": {}},
                     allow_refresh=True)
    assert result["isError"] is False
    body = json.loads(result["content"][0]["text"])
    assert "counts" in body
    client.close()
