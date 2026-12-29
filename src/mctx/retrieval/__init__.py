"""Retrieval subpackage: query normalization, channels, ranking, graph
expansion, token packing and the orchestrating engine."""

from __future__ import annotations

from .channels import Candidate  # noqa: F401
from .engine import (  # noqa: F401
    ContextBundle,
    RetrievalEngine,
    RetrievalOptions,
)
from .packer import TokenPacker  # noqa: F401
from .query import normalize_query  # noqa: F401
from .rank import RankingConfig, fuse_and_rank  # noqa: F401

__all__ = [
    "Candidate",
    "ContextBundle",
    "RetrievalEngine",
    "RetrievalOptions",
    "TokenPacker",
    "normalize_query",
    "RankingConfig",
    "fuse_and_rank",
]
