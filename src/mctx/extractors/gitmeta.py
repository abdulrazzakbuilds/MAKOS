"""Git repository metadata collector (FR-CODE-004).

Runs read-only git commands against a repository root and records branch,
HEAD commit and dirty state as workspace facts. Never writes, never needs
credentials. If git is absent or the root is not a repository, the compiler
records a note and continues - git metadata is optional.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..artifact import utc_now


def collect_git_metadata(root: Path) -> dict | None:
    """Return {branch, commit, dirty_count} or None when not a git repo."""

    def run(args: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                ["git", "-C", str(root)] + args,
                capture_output=True, text=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.strip() or None

    if not (root / ".git").exists():
        return None
    commit = run(["rev-parse", "HEAD"])
    if commit is None:
        return None
    branch = run(["rev-parse", "--abbrev-ref", "HEAD"]) or "detached"
    status = run(["status", "--porcelain"])
    dirty = len([ln for ln in (status or "").splitlines() if ln.strip()])
    return {
        "branch": branch,
        "commit": commit,
        "dirty_count": dirty,
        "collected_at": utc_now(),
    }
