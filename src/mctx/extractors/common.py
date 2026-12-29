"""Shared bundle-building helpers used by every built-in extractor.

Centralizes the deterministic identity recipes (ids.py), content hashing and
locator validation so individual extractors stay small and cannot accidentally
violate the IR contract.
"""

from __future__ import annotations

from typing import Any

from .. import ids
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
from ..tokens import ConservativeEstimator
from .base import ExtractOptions, warning


def rel_path(logical_uri: str) -> str:
    """workspace://<workspace>/<relpath> -> <relpath>"""
    prefix = "workspace://"
    if logical_uri.startswith(prefix):
        rest = logical_uri[len(prefix):]
        return rest.split("/", 1)[1] if "/" in rest else rest
    return logical_uri


class BundleBuilder:
    def __init__(self, source: SourceDescriptor, extractor_id: str,
                 extractor_version: str, options: ExtractOptions):
        self.source = source
        self.extractor_id = extractor_id
        self.extractor_version = extractor_version
        self.options = options
        self.units: list[ContextUnit] = []
        self.chunks: list[EvidenceChunk] = []
        self.symbols: list[SymbolRecord] = []
        self.facts: list[FactRecord] = []
        self.edges: list[EdgeRecord] = []
        self.warnings: list[ExtractionWarning] = []
        self._estimator = ConservativeEstimator()
        self._unit_texts: dict[str, str | None] = {}

    # -- units ---------------------------------------------------------------

    def add_unit(
        self,
        *,
        unit_kind: str,
        locator: dict[str, Any],
        title: str | None = None,
        parent_unit_id: str | None = None,
        qualified_name: str | None = None,
        language: str | None = None,
        text: str | None = None,
        attributes: dict[str, Any] | None = None,
        is_derived: bool = False,
        unit_id: str | None = None,
    ) -> str:
        validate_locator(locator)
        uid = unit_id or ids.unit_id(
            self.source.source_revision_id, unit_kind, locator
        )
        # Units that carry no distinct text (e.g. a file container unit)
        # hash the full source content: the source IS their content.
        content_sha = (sha256_text(text) if text is not None
                       else self.source.sha256)
        self.units.append(ContextUnit(
            unit_id=uid,
            parent_unit_id=parent_unit_id,
            unit_kind=unit_kind,
            title=title,
            qualified_name=qualified_name,
            language=language,
            locator=locator,
            content_sha256=content_sha,
            is_derived=is_derived,
            attributes=attributes or {},
        ))
        self._unit_texts[uid] = text
        return uid

    def update_unit(self, unit_id: str, *,
                    attributes: dict[str, Any] | None = None) -> None:
        """Merge attributes into an already-added unit (by id)."""
        if attributes:
            for unit in self.units:
                if unit.unit_id == unit_id:
                    unit.attributes.update(attributes)
                    return
            raise KeyError(f"unknown unit {unit_id}")

    # -- chunks ---------------------------------------------------------------

    def add_chunk(
        self,
        *,
        unit_id: str,
        chunk_kind: str,
        text: str,
        locator: dict[str, Any],
        attributes: dict[str, Any] | None = None,
        ordinal: int | None = None,
    ) -> str:
        validate_locator(locator)
        content_sha = sha256_text(text)
        cid = ids.chunk_id(
            self.source.source_revision_id,
            self.extractor_id,
            self.extractor_version,
            locator,
            content_sha,
        )
        self.chunks.append(EvidenceChunk(
            chunk_id=cid,
            unit_id=unit_id,
            chunk_kind=chunk_kind,
            text_content=text,
            content_sha256=content_sha,
            locator=locator,
            ordinal=ordinal if ordinal is not None else len(self.chunks),
            token_estimate=self._estimator.count(text),
            attributes=attributes or {},
        ))
        return cid

    # -- symbols / edges / facts ----------------------------------------------

    def add_symbol(self, *, unit_id: str, name: str, symbol_kind: str,
                   qualified_name: str | None = None, language: str | None = None,
                   signature: str | None = None, confidence: float | None = None,
                   semantic_provider: str | None = "parser") -> str:
        qname = qualified_name or name
        sid = ids.symbol_id(unit_id, qname)
        self.symbols.append(SymbolRecord(
            symbol_id=sid,
            unit_id=unit_id,
            name=name,
            symbol_kind=symbol_kind,
            qualified_name=qname,
            language=language,
            signature=signature,
            semantic_provider=semantic_provider,
            confidence=confidence,
        ))
        return sid

    def add_edge(self, *, from_node_id: str, to_node_id: str, edge_type: str,
                 provenance_type: str, evidence_chunk_id: str | None = None,
                 confidence: float | None = None,
                 attributes: dict[str, Any] | None = None) -> str:
        eid = ids.edge_id(from_node_id, to_node_id, edge_type)
        self.edges.append(EdgeRecord(
            edge_id=eid,
            from_node_id=from_node_id,
            to_node_id=to_node_id,
            edge_type=edge_type,
            evidence_chunk_id=evidence_chunk_id,
            provenance_type=provenance_type,
            confidence=confidence,
            attributes=attributes or {},
        ))
        return eid

    def add_fact(self, *, subject: str, predicate: str, value: Any,
                 value_type: str, evidence_chunk_id: str,
                 confidence: float | None = None) -> str:
        fid = ids.fact_id(subject, predicate, evidence_chunk_id)
        import json
        self.facts.append(FactRecord(
            fact_id=fid,
            subject=subject,
            predicate=predicate,
            value=json.dumps(value, ensure_ascii=False, default=str),
            value_type=value_type,
            evidence_chunk_id=evidence_chunk_id,
            confidence=confidence,
            is_derived=False,
        ))
        return fid

    def warn(self, code: str, message: str, **details: Any) -> None:
        self.warnings.append(warning(code, message, **details))

    # -- finalize --------------------------------------------------------------

    def build(self, status: str = "ok",
              parse_coverage: float | None = None) -> ExtractionBundle:
        bundle = ExtractionBundle(
            ir_version="1.0.0",
            source=self.source,
            extractor_id=self.extractor_id,
            extractor_version=self.extractor_version,
            config_fingerprint=self.options.fingerprint(),
            units=self.units,
            chunks=self.chunks,
            symbols=self.symbols,
            facts=self.facts,
            edges=self.edges,
            warnings=self.warnings,
            status=status,
            parse_coverage=parse_coverage,
        )
        bundle.validate()
        return bundle
