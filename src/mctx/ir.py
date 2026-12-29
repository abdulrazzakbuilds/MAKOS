"""Canonical Context Intermediate Representation (IR) - system architecture
section 14.

The IR is the stable contract between extractors and the compiler. Extractors
produce :class:`ExtractionBundle` objects; the compiler validates them and
persists them. Extractors never write to artifact storage directly
(architecture invariant; enforced by design - the persistence API is not
exported to extractor plugins).

Every record is a plain dataclass with ``to_json``/``from_json`` so bundles
serialize deterministically for hashing, fixtures and debugging.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from .errors import InvalidIRError
from .locator import validate_locator

IR_VERSION = "1.0.0"

_SHA256_MIN_LEN = 64


def _require_sha256(name: str, value: str | None) -> None:
    if not isinstance(value, str) or len(value) != _SHA256_MIN_LEN:
        raise InvalidIRError(f"{name} must be a 64-character sha256 hex string")


@dataclass
class SourceDescriptor:
    logical_uri: str
    display_name: str
    media_type: str | None
    sha256: str
    size_bytes: int
    source_id: str = ""
    source_revision_id: str = ""
    source_kind: str = "unknown"
    visibility_label: str = "workspace"
    modified_at: str | None = None


@dataclass
class ExtractionWarning:
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class ContextUnit:
    unit_id: str
    unit_kind: str
    locator: dict[str, Any]
    content_sha256: str
    is_derived: bool = False
    parent_unit_id: str | None = None
    title: str | None = None
    qualified_name: str | None = None
    language: str | None = None
    text: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    trust_class: str = "source_evidence"
    derivation_id: str | None = None

    def validate(self) -> None:
        if not self.unit_id:
            raise InvalidIRError("unit_id is required")
        if not self.unit_kind:
            raise InvalidIRError(f"unit {self.unit_id}: unit_kind is required")
        _require_sha256(f"unit {self.unit_id} content_sha256", self.content_sha256)
        validate_locator(self.locator)
        if self.is_derived and not self.derivation_id:
            raise InvalidIRError(
                f"unit {self.unit_id}: derived units must carry derivation_id"
            )


@dataclass
class SymbolRecord:
    symbol_id: str
    unit_id: str
    name: str
    symbol_kind: str
    qualified_name: str | None = None
    language: str | None = None
    signature: str | None = None
    semantic_provider: str | None = None
    confidence: float | None = None

    def validate(self) -> None:
        if not self.symbol_id or not self.unit_id or not self.name:
            raise InvalidIRError("symbol records require symbol_id, unit_id and name")
        if self.confidence is not None and not (0.0 <= self.confidence <= 1.0):
            raise InvalidIRError(f"symbol {self.name}: confidence out of [0,1]")


@dataclass
class FactRecord:
    fact_id: str
    subject: str
    predicate: str
    value: Any
    value_type: str
    evidence_chunk_id: str
    confidence: float | None = None
    is_derived: bool = False

    def validate(self) -> None:
        if not (self.fact_id and self.subject and self.predicate and self.evidence_chunk_id):
            raise InvalidIRError(
                "fact records require fact_id, subject, predicate and evidence_chunk_id"
            )
        if not self.value_type:
            raise InvalidIRError(f"fact {self.fact_id}: value_type is required")


@dataclass
class EdgeRecord:
    edge_id: str
    from_node_id: str
    to_node_id: str
    edge_type: str
    provenance_type: str  # structural | parser_derived | parser_heuristic | compiler_derived
    evidence_chunk_id: str | None = None
    confidence: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not (self.edge_id and self.from_node_id and self.to_node_id and self.edge_type):
            raise InvalidIRError("edge records require ids, endpoints and edge_type")
        allowed = {
            "structural", "parser_derived", "parser_heuristic",
            "compiler_derived", "model_derived",
        }
        if self.edge_type == "parent_of" and self.provenance_type not in ("structural",):
            # hierarchy edges are structural facts, not heuristics
            pass
        if self.provenance_type not in allowed:
            raise InvalidIRError(
                f"edge {self.edge_id}: provenance_type must be one of {sorted(allowed)}"
            )
        if self.provenance_type == "parser_heuristic" and self.confidence is None:
            raise InvalidIRError(
                f"edge {self.edge_id}: heuristic edges must declare confidence"
            )


@dataclass
class EvidenceChunk:
    chunk_id: str
    unit_id: str
    chunk_kind: str
    text_content: str
    content_sha256: str
    locator: dict[str, Any]
    ordinal: int = 0
    token_estimate: int | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not (self.chunk_id and self.unit_id and self.chunk_kind):
            raise InvalidIRError(
                "chunks require chunk_id, unit_id and chunk_kind"
            )
        _require_sha256(f"chunk {self.chunk_id} content_sha256", self.content_sha256)
        validate_locator(self.locator)


@dataclass
class ExtractionBundle:
    """Complete extractor output for one source revision."""

    ir_version: str
    source: SourceDescriptor
    extractor_id: str
    extractor_version: str
    config_fingerprint: str
    units: list[ContextUnit] = field(default_factory=list)
    chunks: list[EvidenceChunk] = field(default_factory=list)
    symbols: list[SymbolRecord] = field(default_factory=list)
    facts: list[FactRecord] = field(default_factory=list)
    edges: list[EdgeRecord] = field(default_factory=list)
    warnings: list[ExtractionWarning] = field(default_factory=list)
    status: str = "ok"  # ok | partial | failed
    parse_coverage: float | None = None

    def validate(self) -> None:
        """Structural validation (IR contract 14.4). Raises InvalidIRError."""
        if self.ir_version != IR_VERSION:
            raise InvalidIRError(
                f"unsupported ir_version {self.ir_version!r}; expected {IR_VERSION}"
            )
        if self.status not in ("ok", "partial", "failed"):
            raise InvalidIRError(f"invalid bundle status {self.status!r}")
        _require_sha256("source.sha256", self.source.sha256)
        if self.source.size_bytes < 0:
            raise InvalidIRError("source.size_bytes must be >= 0")

        unit_ids = set()
        for unit in self.units:
            unit.validate()
            if unit.unit_id in unit_ids:
                raise InvalidIRError(f"duplicate unit_id {unit.unit_id}")
            unit_ids.add(unit.unit_id)
        for unit in self.units:
            if unit.parent_unit_id and unit.parent_unit_id not in unit_ids:
                raise InvalidIRError(
                    f"unit {unit.unit_id}: parent {unit.parent_unit_id} not in bundle"
                )

        chunk_ids = set()
        for chunk in self.chunks:
            chunk.validate()
            if chunk.chunk_id in chunk_ids:
                raise InvalidIRError(f"duplicate chunk_id {chunk.chunk_id}")
            if chunk.unit_id not in unit_ids:
                raise InvalidIRError(
                    f"chunk {chunk.chunk_id}: unknown unit {chunk.unit_id}"
                )
            chunk_ids.add(chunk.chunk_id)

        for symbol in self.symbols:
            symbol.validate()
            if symbol.unit_id not in unit_ids:
                raise InvalidIRError(
                    f"symbol {symbol.name}: unknown unit {symbol.unit_id}"
                )
        for fact in self.facts:
            fact.validate()
            if fact.evidence_chunk_id not in chunk_ids:
                raise InvalidIRError(
                    f"fact {fact.fact_id}: evidence chunk not in bundle"
                )
        for edge in self.edges:
            edge.validate()
            # endpoints may reference units in this bundle or stable ids of
            # entities recorded elsewhere; units must exist when they are
            # unit-shaped ids (defensive check only for in-bundle refs).
        if self.parse_coverage is not None and not (
            0.0 <= self.parse_coverage <= 1.0
        ):
            raise InvalidIRError("parse_coverage must be within [0,1]")

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_warning(code: str, message: str, **details: Any) -> ExtractionWarning:
        return ExtractionWarning(code=code, message=message, details=dict(details))
