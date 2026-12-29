"""Shared pytest fixtures: a compiled sample workspace artifact per session."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mctx.artifact import Artifact  # noqa: E402
from mctx.compiler import Compiler  # noqa: E402
from mctx.sdk import MCTXClient  # noqa: E402

SAMPLE = ROOT / "examples" / "sample-workspace"


@pytest.fixture()
def sample_ws() -> Path:
    return SAMPLE


@pytest.fixture()
def compiled(tmp_path: Path) -> MCTXClient:
    """A client over a freshly compiled sample workspace artifact."""
    client = MCTXClient(tmp_path / "test.mctx")
    client.create_workspace("test-ws")
    client.compile([SAMPLE])
    return client


@pytest.fixture()
def artifact_rw(tmp_path: Path):
    art = Artifact.create(tmp_path / "a.mctx", "w")
    yield art
    art.close()


@pytest.fixture()
def tiny_ws(tmp_path: Path) -> Path:
    """Minimal workspace built inline for precise assertions."""
    ws = tmp_path / "tiny"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    '''Add two numbers.'''\n"
        "    return a + b\n"
        "\n"
        "def mul(a, b):\n"
        "    return a * b\n"
    )
    (ws / "notes.md").write_text(
        "# Notes\n\nSome intro text.\n\n## Math\n\nAdding works.\n"
    )
    return ws
