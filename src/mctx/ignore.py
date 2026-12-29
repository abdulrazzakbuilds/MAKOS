"""Ignore-rule matching (``.mctxignore`` + built-in defaults).

Implements FR-SRC-005: gitignore-style patterns with deterministic,
test-covered semantics. Supported pattern grammar (a pragmatic subset of
gitignore):

* blank lines and ``#`` comments are ignored;
* ``!`` prefix negates (last matching rule wins);
* trailing ``/`` matches directories only;
* leading ``/`` anchors the pattern at the workspace root;
* ``**`` matches any number of path segments;
* ``*`` matches within one segment, ``?`` one character;
* a pattern without ``/`` matches the basename at any depth.
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path, PurePosixPath

from .security import DEFAULT_IGNORE_PATTERNS


class IgnoreRules:
    def __init__(self, patterns: list[str] | None = None,
                 extra_defaults: list[str] | None = None):
        self._rules: list[tuple[bool, str, bool, bool]] = []  # (negated, regex, dir_only, anchored)
        for pattern in (extra_defaults or DEFAULT_IGNORE_PATTERNS) + (patterns or []):
            self.add(pattern)

    def add(self, pattern: str) -> None:
        pattern = pattern.rstrip("\n")
        if not pattern.strip() or pattern.lstrip().startswith("#"):
            return
        negated = pattern.startswith("!")
        if negated:
            pattern = pattern[1:]
        dir_only = pattern.endswith("/")
        if dir_only:
            pattern = pattern[:-1]
        anchored = pattern.startswith("/")
        if anchored:
            pattern = pattern[1:]
        if not pattern:
            return
        regex = self._compile(pattern, anchored)
        self._rules.append((negated, regex, dir_only, anchored))

    @staticmethod
    def _compile(pattern: str, anchored: bool) -> re.Pattern[str]:
        # translate glob to regex over posix relative paths
        parts = pattern.split("/")
        out: list[str] = []
        for i, part in enumerate(parts):
            if part == "**":
                if i == 0:
                    out.append("(?:[^/]+/)*")  # any leading dirs
                else:
                    out.append("(?:[^/]+/)*")  # any middle dirs
                continue
            seg = fnmatch.translate(part).replace(r"(?s:", "(?s:^").replace(r")\Z", "$)")
            # fnmatch.translate gives '(?s:...)\Z'; keep simple
            seg = re.escape(part).replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
            out.append(seg)
            if i < len(parts) - 1:
                out.append("/")
        body = "".join(out)
        if not anchored:
            # match basename at any depth or full path from any root
            regex = f"(?:^|.*/){body}(?:/|$)" if "/" in pattern else f"(?:^|.*/){body}(?:/|$)"
        else:
            regex = f"^{body}(?:/|$)"
        return re.compile(regex)

    def matches(self, rel_path: str, is_dir: bool = False) -> bool:
        """True when the path is ignored. Last matching rule wins."""
        rel = PurePosixPath(rel_path).as_posix().lstrip("/")
        ignored = False
        for negated, regex, dir_only, _anchored in self._rules:
            if dir_only and not is_dir:
                # dir-only patterns also ignore files under the directory
                if regex.search(rel + "/") or regex.search(rel):
                    # only if the pattern can match an ancestor dir
                    if self._dir_pattern_covers(regex, rel):
                        ignored = not negated
                continue
            if regex.search(rel):
                ignored = not negated
        return ignored

    @staticmethod
    def _dir_pattern_covers(regex: re.Pattern[str], rel: str) -> bool:
        # does the dir-only pattern match some ancestor directory of rel?
        parts = rel.split("/")
        for i in range(1, len(parts)):
            ancestor = "/".join(parts[:i])
            if regex.search(ancestor):
                return True
        return False

    @classmethod
    def load(cls, root: Path) -> "IgnoreRules":
        """Load ``.mctxignore`` from ``root`` if present."""
        ignore_file = root / ".mctxignore"
        patterns: list[str] = []
        if ignore_file.is_file():
            patterns = ignore_file.read_text(encoding="utf-8").splitlines()
        return cls(patterns)


def iter_workspace_files(root: Path, rules: IgnoreRules) -> tuple[list[str], list[dict]]:
    """Enumerate files under ``root`` obeying ignore rules.

    Returns (included_relative_paths, ignored_entries) - ignoring is visible,
    never silent (FR-SRC-006).
    """
    included: list[str] = []
    ignored: list[dict] = []
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        # prune ignored directories in-place
        keep: list[str] = []
        for d in list(dirnames):
            rel = f"{rel_dir}/{d}" if rel_dir else d
            if rules.matches(rel, is_dir=True):
                ignored.append({"path": rel, "reason": "ignore_rule"})
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            rel = f"{rel_dir}/{f}" if rel_dir else f
            if rules.matches(rel, is_dir=False):
                ignored.append({"path": rel, "reason": "ignore_rule"})
            else:
                included.append(rel)
    included.sort()
    return included, ignored
