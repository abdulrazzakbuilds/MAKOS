"""Declarative context profiles (architecture 19).

Profiles are YAML or JSON documents that express retrieval policy, source
scope and packing behavior. They contain NO executable code - validated
fields only (a profile can never carry shell commands, Python snippets, SQL
or file mutations).

Runtime validation is code-based (explicit checks below). The JSON Schema
files in ``schemas/`` are shipped for external tooling and stay in sync via
tests.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import InvalidProfileError
from .retrieval.engine import ALL_VISIBILITIES
from .retrieval.query import DETAIL_LEVELS, TASK_TYPES

_ALLOWED_EDGE_TYPES = {"imports", "references", "tested_by", "parent",
                       "calls", "foreign_key", "belongs_to_schema"}
_ALLOWED_TASK = set(TASK_TYPES)
_ALLOWED_DETAIL = set(DETAIL_LEVELS)


@dataclass
class ContextProfile:
    profile_id: str
    version: int = 1
    name: str = ""
    description: str = ""
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    task_type: str = "general"
    detail_level: str = "evidence"
    exactness: str = "balanced"
    token_budget_default: int = 6000
    max_graph_hops: int = 1
    allowed_edges: list[str] = field(
        default_factory=lambda: ["imports", "references", "tested_by",
                                 "parent"])
    include_tests: bool = True
    include_parent_context: bool = True
    include_summaries: bool = False
    include_exact_quotes: bool = True
    include_code_bodies: bool = True
    visibilities: list[str] = field(default_factory=list)
    source_kinds: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "source_scope": {"include": self.include, "exclude": self.exclude},
            "retrieval": {
                "task_type": self.task_type,
                "detail_level": self.detail_level,
                "exactness": self.exactness,
                "graph": {"max_hops": self.max_graph_hops,
                          "allowed_edges": self.allowed_edges},
                "token_budget_default": self.token_budget_default,
                "include_tests": self.include_tests,
                "include_parent_context": self.include_parent_context,
                "include_summaries": self.include_summaries,
                "include_exact_quotes": self.include_exact_quotes,
                "include_code_bodies": self.include_code_bodies,
            },
            "security": {"visibilities": self.visibilities,
                         "source_kinds": self.source_kinds},
        }


def validate_profile(data: dict[str, Any]) -> ContextProfile:
    """Validate a parsed profile document; raise InvalidProfileError."""
    if not isinstance(data, dict):
        raise InvalidProfileError("profile must be a mapping")
    pid = data.get("profile_id")
    if not pid or not isinstance(pid, str) or not pid.replace("_", "-").replace(
            "-", "").isalnum():
        raise InvalidProfileError(
            "profile_id is required and must be a slug (letters, digits, -_)")
    version = data.get("version", 1)
    if not isinstance(version, int) or version < 1:
        raise InvalidProfileError("version must be a positive integer")

    retrieval = data.get("retrieval", {})
    if not isinstance(retrieval, dict):
        raise InvalidProfileError("retrieval must be a mapping")
    task = retrieval.get("task_type", "general")
    if task not in _ALLOWED_TASK:
        raise InvalidProfileError(
            f"unknown task_type {task!r}; one of {sorted(_ALLOWED_TASK)}")
    detail = retrieval.get("detail_level", "evidence")
    if detail not in _ALLOWED_DETAIL:
        raise InvalidProfileError(
            f"unknown detail_level {detail!r}; one of {sorted(_ALLOWED_DETAIL)}")
    budget = retrieval.get("token_budget_default", 6000)
    if not isinstance(budget, int) or not 200 <= budget <= 2_000_000:
        raise InvalidProfileError(
            "token_budget_default must be an int in [200, 2000000]")

    graph = retrieval.get("graph", {})
    hops = graph.get("max_hops", 1)
    if not isinstance(hops, int) or not 0 <= hops <= 4:
        raise InvalidProfileError("graph.max_hops must be an int in [0, 4]")
    edges = graph.get("allowed_edges", ["imports", "references", "tested_by",
                                        "parent"])
    if not isinstance(edges, list) or not set(edges) <= _ALLOWED_EDGE_TYPES:
        raise InvalidProfileError(
            f"allowed_edges must be a subset of {sorted(_ALLOWED_EDGE_TYPES)}")

    scope = data.get("source_scope", {})
    for key in ("include", "exclude"):
        patterns = scope.get(key, [])
        if not isinstance(patterns, list) or not all(
                isinstance(p, str) for p in patterns):
            raise InvalidProfileError(f"source_scope.{key} must be a list of"
                                      " glob strings")

    security = data.get("security", {})
    vis = security.get("visibilities", [])
    if vis and (not isinstance(vis, list) or
                not set(vis) <= set(ALL_VISIBILITIES)):
        raise InvalidProfileError(
            f"security.visibilities must be a subset of"
            f" {list(ALL_VISIBILITIES)}")

    # reject anything that smells like executable content (policy: profiles
    # are declarative data, never code)
    _reject_executable(data)

    return ContextProfile(
        profile_id=pid,
        version=version,
        name=data.get("name", pid),
        description=data.get("description", ""),
        include=list(scope.get("include", [])),
        exclude=list(scope.get("exclude", [])),
        task_type=task,
        detail_level=detail,
        exactness=retrieval.get("exactness", "balanced"),
        token_budget_default=budget,
        max_graph_hops=hops,
        allowed_edges=list(edges),
        include_tests=bool(retrieval.get("include_tests", True)),
        include_parent_context=bool(
            retrieval.get("include_parent_context", True)),
        include_summaries=bool(retrieval.get("include_summaries", False)),
        include_exact_quotes=bool(
            retrieval.get("include_exact_quotes", True)),
        include_code_bodies=bool(retrieval.get("include_code_bodies", True)),
        visibilities=list(vis),
        source_kinds=list(security.get("source_kinds", [])),
    )


_FORBIDDEN_KEYS = {"run", "exec", "shell", "command", "python", "script",
                   "sql", "eval", "system", "subprocess"}


def _reject_executable(node: Any, path: str = "") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _FORBIDDEN_KEYS:
                raise InvalidProfileError(
                    f"profiles are declarative; forbidden key {key!r} at"
                    f" {path or 'root'}")
            _reject_executable(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _reject_executable(value, f"{path}[{i}]")


def load_profile(path: str | Path) -> ContextProfile:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise InvalidProfileError(
                "PyYAML is required for YAML profiles (pip install mctx[yaml])"
            ) from exc
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    return validate_profile(data)


def profile_to_options(profile: ContextProfile,
                       token_budget: int | None = None):
    from .retrieval.engine import RetrievalOptions

    return RetrievalOptions(
        task_type=profile.task_type,
        detail_level=profile.detail_level,
        token_budget=token_budget or profile.token_budget_default,
        max_graph_hops=profile.max_graph_hops,
        allowed_edges=set(profile.allowed_edges),
        include_parents=profile.include_parent_context,
        source_filters={
            "paths": profile.include or [],
            "source_kinds": profile.source_kinds or [],
        },
        visibilities=tuple(profile.visibilities) if profile.visibilities
        else ALL_VISIBILITIES,
    )
