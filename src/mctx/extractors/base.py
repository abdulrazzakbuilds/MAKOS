"""Extractor plugin contract and registry (system architecture 14.5).

An extractor is a deterministic, side-effect-free transformer from source
bytes to a validated :class:`~mctx.ir.ExtractionBundle`. Contract rules:

1. ``probe`` is cheap, deterministic and side-effect free;
2. ``extract`` never mutates source data and never writes to the artifact;
3. extractor exceptions are classified and recorded; one file's failure must
   not crash a workspace job (the compiler enforces this);
4. output declares its provenance: exact, normalized, heuristic or derived;
5. extractors are version-pinned inside the artifact via
   (extractor_id, extractor_version, config_fingerprint).

Third-party extractors register through :func:`register_extractor` without
touching compiler internals (FR-EXT-001).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..errors import ExtractorError
from ..hashing import sha256_text
from ..ir import (
    ContextUnit,
    EdgeRecord,
    EvidenceChunk,
    ExtractionBundle,
    ExtractionWarning,
    FactRecord,
    SourceDescriptor,
    SymbolRecord,
)
from ..locator import validate_locator


@dataclass
class ProbeResult:
    """Cheap capability signal for source-type detection (FR-SRC-003).

    ``score``: 0.0 = cannot handle, 1.0 = fully confident. Detection must
    combine content signature with extension; extension alone is never
    sufficient for ambiguous or risky input.
    """

    score: float
    notes: str = ""


@dataclass
class ExtractOptions:
    """Per-extraction configuration. Changes here change the
    config_fingerprint and therefore revision identity."""

    max_chunk_chars: int = 6000
    redact_secrets: bool = True
    include_bodies: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def fingerprint(self) -> str:
        return sha256_text(
            f"max_chunk_chars={self.max_chunk_chars};"
            f"redact_secrets={self.redact_secrets};"
            f"include_bodies={self.include_bodies}"
        )


class Extractor:
    """Base class. Subclasses set ``extractor_id``/``version`` and implement
    ``probe``/``extract``."""

    extractor_id: str = "mctx.extractor.abstract"
    version: str = "0.0.0"
    handles_media_types: tuple[str, ...] = ()
    handles_extensions: tuple[str, ...] = ()

    def probe(self, path_bytes_head: bytes, media_hint: str | None,
              extension: str) -> ProbeResult:  # pragma: no cover - interface
        raise NotImplementedError

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions) -> ExtractionBundle:  # pragma: no cover
        raise NotImplementedError

    def health_check(self) -> dict[str, Any]:
        return {"extractor_id": self.extractor_id, "healthy": True}


# --- registry ----------------------------------------------------------------

_REGISTRY: dict[str, Extractor] = {}


def register_extractor(extractor: Extractor, *, override: bool = False) -> None:
    if extractor.extractor_id in _REGISTRY and not override:
        raise ExtractorError(
            f"extractor already registered: {extractor.extractor_id}"
        )
    _REGISTRY[extractor.extractor_id] = extractor


def all_extractors() -> dict[str, Extractor]:
    return dict(_REGISTRY)


def select_extractor(
    head: bytes, extension: str, media_hint: str | None = None
) -> tuple[Extractor | None, ProbeResult]:
    """Pick the highest-scoring extractor. None => unsupported (reported,
    never silently skipped)."""
    best: Extractor | None = None
    best_result = ProbeResult(0.0)
    for extractor in _REGISTRY.values():
        result = extractor.probe(head, media_hint, extension)
        if result.score > best_result.score:
            best, best_result = extractor, result
    if best is None or best_result.score < 0.5:
        return None, best_result
    return best, best_result


# --- shared helpers -----------------------------------------------------------


def make_chunk(
    *,
    chunk_id: str,
    unit_id: str,
    chunk_kind: str,
    text: str,
    locator: dict[str, Any],
    ordinal: int,
    content_sha256: str,
    token_estimate: int | None = None,
    attributes: dict[str, Any] | None = None,
) -> EvidenceChunk:
    validate_locator(locator)
    return EvidenceChunk(
        chunk_id=chunk_id,
        unit_id=unit_id,
        chunk_kind=chunk_kind,
        text_content=text,
        content_sha256=content_sha256,
        locator=locator,
        ordinal=ordinal,
        token_estimate=token_estimate,
        attributes=attributes or {},
    )


def warning(code: str, message: str, **details: Any) -> ExtractionWarning:
    return ExtractionWarning(code=code, message=message, details=dict(details))


__all__ = [
    "ProbeResult",
    "ExtractOptions",
    "Extractor",
    "register_extractor",
    "all_extractors",
    "select_extractor",
    "make_chunk",
    "warning",
    "ContextUnit",
    "EdgeRecord",
    "EvidenceChunk",
    "ExtractionBundle",
    "ExtractionWarning",
    "FactRecord",
    "SourceDescriptor",
    "SymbolRecord",
]
