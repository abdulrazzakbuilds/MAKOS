"""Security gate + CLI + profiles end-to-end tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mctx.artifact import Artifact
from mctx.compiler import Compiler
from mctx.errors import MCTXError, PolicyBlockedError
from mctx.profiles import load_profile, validate_profile
from mctx.sdk import MCTXClient
from mctx.security import SecurityPolicy


# -- security gate ------------------------------------------------------------------


def _ws_with(tmp_path, name: str, content: str) -> Path:
    ws = tmp_path / "sec"
    ws.mkdir(exist_ok=True)
    (ws / name).write_text(content)
    return ws


def test_env_file_blocked(tmp_path):
    ws = _ws_with(tmp_path, ".env", "PASSWORD=hunter2\n")
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    blocked = [r for r in report.results if r.status == "blocked"]
    assert blocked and blocked[0].reason and ".env" in blocked[0].path
    client.close()


def test_private_key_content_blocked(tmp_path):
    pem = ("-----BEGIN RSA PRIVATE KEY-----\n"
           "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn/JcIV9vLVS0r3y3cZCeB+\n"
           "-----END RSA PRIVATE KEY-----\n")
    ws = _ws_with(tmp_path, "key_material.txt", pem)
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    blocked = [r for r in report.results if r.status == "blocked"]
    assert blocked and "private_key_block" in blocked[0].reason
    # blocked content never entered the artifact
    art = client.open(readonly=True)
    count = art._conn.execute(
        "SELECT count(*) FROM chunks WHERE text_content LIKE '%PRIVATE KEY%'"
    ).fetchone()[0]
    assert count == 0
    art.close()
    client.close()


def test_aws_key_blocked(tmp_path):
    ws = _ws_with(tmp_path, "config.txt",
                  "key = AKIAIOSFODNN7EXAMPLE\nnote = this is a note\n")
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    assert any(r.status == "blocked" for r in report.results)
    client.close()


def test_oversized_file_blocked(tmp_path):
    ws = tmp_path / "big"
    ws.mkdir()
    (ws / "huge.txt").write_bytes(b"x" * 1000)
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    policy = SecurityPolicy(max_file_bytes=100)
    report = client.compile([ws], policy=policy)
    assert any(r.status == "blocked" and r.reason and "size" in r.reason
               for r in report.results)
    client.close()


def test_symlink_escape_blocked(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside content\n")
    ws = tmp_path / "linked"
    ws.mkdir()
    (ws / "inside.txt").write_text("inside\n")
    link = ws / "escape.txt"
    link.symlink_to(outside / "secret.txt")
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    statuses = {r.path.rsplit("/", 1)[-1]: r.status for r in report.results}
    assert statuses["inside.txt"] == "indexed"
    assert statuses["escape.txt"] == "blocked"
    client.close()


def test_yaml_secret_value_redacted(tmp_path):
    ws = tmp_path / "cfg"
    ws.mkdir()
    (ws / "svc.yaml").write_text(
        "name: svc\napi_key: sk-1234567890abcdefghij\nport: 90\n")
    pytest.importorskip("yaml")
    client = MCTXClient(tmp_path / "s.mctx")
    client.create_workspace("w")
    report = client.compile([ws])
    assert all(r.status == "indexed" for r in report.results)
    art = client.open(readonly=True)
    stored = art._conn.execute(
        "SELECT text_content FROM chunks WHERE chunk_kind='config_key'"
    ).fetchall()
    joined = " ".join(r[0] for r in stored)
    assert "sk-1234567890abcdefghij" not in joined
    assert "[REDACTED]" in joined
    art.close()
    client.close()


# -- profiles -------------------------------------------------------------------------


def test_profile_validation_roundtrip(tmp_path):
    pytest.importorskip("yaml")
    p = tmp_path / "prof.yaml"
    p.write_text(
        "profile_id: auth-debug\n"
        "version: 1\n"
        "name: Auth Debugging\n"
        "source_scope:\n"
        "  include:\n"
        "    - 'src/auth/**'\n"
        "retrieval:\n"
        "  task_type: debugging\n"
        "  detail_level: evidence\n"
        "  graph:\n"
        "    max_hops: 2\n"
        "    allowed_edges: [imports, tested_by, parent]\n"
        "  token_budget_default: 5000\n"
    )
    profile = load_profile(p)
    assert profile.profile_id == "auth-debug"
    assert profile.max_graph_hops == 2


def test_profile_rejects_executable_keys(tmp_path):
    with pytest.raises(MCTXError):
        validate_profile({"profile_id": "evil", "retrieval":
                          {"run": "rm -rf /"}})


def test_profile_rejects_bad_values():
    with pytest.raises(MCTXError):
        validate_profile({"profile_id": "x", "retrieval":
                          {"task_type": "nonsense"}})
    with pytest.raises(MCTXError):
        validate_profile({"profile_id": "x", "retrieval":
                          {"token_budget_default": 5}})


# -- CLI end-to-end ----------------------------------------------------------------------


def run_cli(*args):
    from mctx.cli import main
    return main(list(args))


def test_cli_full_workflow(tmp_path, sample_ws, capsys):
    art = tmp_path / "cli.mctx"
    rc = run_cli("init", "acme", "--output", str(art), "--json")
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["artifact_id"].startswith("mctx_")

    rc = run_cli("index", str(art), str(sample_ws), "--json")
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    counts = out["counts"]
    assert counts.get("indexed", 0) >= 10
    assert counts.get("blocked", 0) == 1  # .env

    rc = run_cli("query", str(art), "validateAccessToken",
                 "--task", "coding", "--budget", "2500")
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["items"]
    assert out["items"][0]["title"] == "validateAccessToken"
    assert out["token_accounting"]["used"] <= 2500
    handle = out["expand_handle"]

    rc = run_cli("expand", str(art), handle, "--budget", "1500")
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "parent_context_id" in out

    rc = run_cli("verify", str(art), "--deep", "--json")
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True

    rc = run_cli("stats", str(art))
    assert rc == 0

    rc = run_cli("inspect", str(art))
    assert rc == 0


def test_cli_verify_fails_on_corruption(tmp_path, sample_ws, capsys):
    art = tmp_path / "bad.mctx"
    run_cli("init", "x", "--output", str(art), "--json")
    run_cli("index", str(art), str(sample_ws))
    capsys.readouterr()
    # corrupt: point active generation at a nonexistent id
    a = Artifact.open(art)
    a.meta_set("source_count", 99999)  # meta no longer matches reality
    a.close()
    rc = run_cli("verify", str(art), "--json")
    assert rc == 3  # verification failed exit code
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False


def test_cli_rejects_wrong_file(tmp_path, capsys):
    bogus = tmp_path / "bogus.mctx"
    bogus.write_bytes(b"not sqlite at all")
    rc = run_cli("inspect", str(bogus))
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"]["code"] == "MCTX_INVALID_ARTIFACT"
