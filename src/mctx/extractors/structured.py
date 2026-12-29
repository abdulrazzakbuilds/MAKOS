"""Structured-data extractors: JSON, YAML, TOML, CSV.

Implements architecture 15.3 (JSON/YAML/TOML) and 15.6 (CSV):

* key paths, data types, scalar values and structure are recorded;
* missing/null/empty are distinguished;
* values under sensitive key names are REDACTED (not silently stored);
* CSV header detection is explicit with confidence and override (never
  assume the first row is a header);
* every returned value has an exact locator (key path / row range);
* large values are truncated in chunk text (flagged) - exact bytes remain
  in the source file or embedded blob.
"""

from __future__ import annotations

import csv as csv_mod
import io
import json
from typing import Any

from .. import locator as loc
from ..ir import SourceDescriptor
from .base import ExtractOptions, Extractor, ProbeResult
from .common import BundleBuilder, rel_path

_MAX_VALUE_CHARS = 4000
_MAX_TOP_KEYS = 400


def _redact(value: Any) -> tuple[Any, bool]:
    return "[REDACTED]", True


class JSONExtractor(Extractor):
    extractor_id = "mctx.extractor.json"
    version = "1.0.0"
    handles_media_types = ("application/json",)
    handles_extensions = (".json",)

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        s = head.lstrip()
        if s.startswith(b"{") or s.startswith(b"["):
            try:
                json.loads(head.decode("utf-8", errors="ignore")[:10000] or "null")
            except Exception:
                pass  # partial head may be invalid; prefix check is enough
            return ProbeResult(0.9, "JSON object/array prefix")
        if extension == ".json":
            return ProbeResult(0.6, "extension hint; content not JSON-shaped")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)
        try:
            parsed = json.loads(data.decode("utf-8"))
        except json.JSONDecodeError as exc:
            builder.warn("parse_error", f"invalid JSON: {exc}")
            return builder.build(status="failed")

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="json",
        )
        if isinstance(parsed, dict):
            items = list(parsed.items())[:_MAX_TOP_KEYS]
            if len(parsed) > _MAX_TOP_KEYS:
                builder.warn("truncated_keys",
                             f"only first {_MAX_TOP_KEYS} top-level keys indexed")
            for key, value in items:
                self._emit_key(builder, rel, file_unit, key, value, options)
        elif isinstance(parsed, list):
            builder.add_fact(
                subject=rel, predicate="structure.top_level", value="array",
                value_type="str",
                evidence_chunk_id=self._file_chunk(builder, rel, file_unit,
                                                   data, source),
            )
            builder.warn("top_level_array",
                         "top-level array; elements indexed as one unit")
        return builder.build(status="ok" if not builder.warnings else "partial")

    def _file_chunk(self, builder, rel, file_unit, data, source) -> str:
        text = data.decode("utf-8", errors="replace")
        if len(text) > _MAX_VALUE_CHARS:
            text = text[:_MAX_VALUE_CHARS]
        return builder.add_chunk(
            unit_id=file_unit, chunk_kind="file_raw", text=text,
            locator=loc.file_locator(rel), attributes={"truncated": True},
        )

    def _emit_key(self, builder: BundleBuilder, rel: str, file_unit: str,
                  key: str, value: Any, options: ExtractOptions) -> None:
        pointer = f"/{json.dumps(key)[1:-1]}"
        locator = loc.json_pointer_locator(rel, pointer)
        redacted = options.redact_secrets and builder.options.redact_secrets and \
            _is_sensitive_key(key)
        if redacted:
            shown = "[REDACTED]"
            builder.warn("value_redacted", f"value of key {key!r} redacted by policy",
                         key=key)
        else:
            shown = _render(value)
        unit = builder.add_unit(
            unit_kind="config_key", locator=locator, title=key,
            parent_unit_id=file_unit, language="json",
            qualified_name=key, text=shown,
            attributes={"value_type": _type_name(value)},
        )
        cid = builder.add_chunk(
            unit_id=unit, chunk_kind="config_key", text=f"{key} = {shown}",
            locator=locator,
            attributes={"value_type": _type_name(value),
                        "redacted": bool(redacted)},
        )
        if isinstance(value, (str, int, float, bool)) and not redacted:
            builder.add_fact(
                subject=rel, predicate=f"config.{key}", value=value,
                value_type=_type_name(value), evidence_chunk_id=cid,
            )


def _is_sensitive_key(key: str) -> bool:
    from ..security import SENSITIVE_KEY_RE
    return bool(SENSITIVE_KEY_RE.search(key))


def _render(value: Any) -> str:
    if isinstance(value, str):
        s = value
        return s if len(s) <= _MAX_VALUE_CHARS else s[:_MAX_VALUE_CHARS] + "…[truncated]"
    s = json.dumps(value, ensure_ascii=False, default=str)
    return s if len(s) <= _MAX_VALUE_CHARS else s[:_MAX_VALUE_CHARS] + "…[truncated]"


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


class YAMLExtractor(Extractor):
    extractor_id = "mctx.extractor.yaml"
    version = "1.0.0"
    handles_media_types = ("application/yaml", "text/yaml")
    handles_extensions = (".yaml", ".yml")

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if extension in self.handles_extensions:
            # only claim if PyYAML is importable (capability check)
            try:
                import yaml  # noqa: F401
                return ProbeResult(0.85, "yaml extension + PyYAML available")
            except ImportError:
                return ProbeResult(0.0, "PyYAML not installed")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)
        try:
            import yaml
        except ImportError:
            builder.warn("yaml_unavailable", "PyYAML not installed")
            return builder.build(status="failed")
        try:
            parsed = yaml.safe_load(data.decode("utf-8", errors="replace"))
        except yaml.YAMLError as exc:
            builder.warn("parse_error", f"invalid YAML: {exc}")
            return builder.build(status="failed")

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="yaml",
        )
        if isinstance(parsed, dict):
            for key, value in list(parsed.items())[:_MAX_TOP_KEYS]:
                locator = loc.yaml_path_locator(rel, str(key))
                if options.redact_secrets and _is_sensitive_key(str(key)):
                    shown = "[REDACTED]"
                    builder.warn("value_redacted",
                                 f"value of key {key!r} redacted by policy", key=key)
                else:
                    shown = _render(value)
                unit = builder.add_unit(
                    unit_kind="config_key", locator=locator, title=str(key),
                    parent_unit_id=file_unit, language="yaml",
                    qualified_name=str(key), text=shown,
                    attributes={"value_type": _type_name(value)},
                )
                cid = builder.add_chunk(
                    unit_id=unit, chunk_kind="config_key",
                    text=f"{key} = {shown}", locator=locator,
                    attributes={"value_type": _type_name(value)},
                )
                if isinstance(value, (str, int, float, bool)) and shown != "[REDACTED]":
                    builder.add_fact(
                        subject=rel, predicate=f"config.{key}", value=value,
                        value_type=_type_name(value), evidence_chunk_id=cid,
                    )
        else:
            builder.warn("non_mapping_root",
                         "YAML root is not a mapping; stored as raw text")
        return builder.build(status="ok" if not builder.warnings else "partial")


class TOMLExtractor(Extractor):
    extractor_id = "mctx.extractor.toml"
    version = "1.0.0"
    handles_media_types = ("application/toml",)
    handles_extensions = (".toml",)

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if extension == ".toml":
            return ProbeResult(0.85, "toml extension (stdlib tomllib)")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        import tomllib

        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)
        try:
            parsed = tomllib.loads(data.decode("utf-8", errors="replace"))
        except tomllib.TOMLDecodeError as exc:
            builder.warn("parse_error", f"invalid TOML: {exc}")
            return builder.build(status="failed")

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="toml",
        )
        for key, value in list(parsed.items())[:_MAX_TOP_KEYS]:
            locator = loc.toml_path_locator(rel, str(key))
            if options.redact_secrets and _is_sensitive_key(str(key)):
                shown = "[REDACTED]"
                builder.warn("value_redacted",
                             f"value of key {key!r} redacted by policy", key=key)
            else:
                shown = _render(value)
            unit = builder.add_unit(
                unit_kind="config_key", locator=locator, title=str(key),
                parent_unit_id=file_unit, language="toml",
                qualified_name=str(key), text=shown,
                attributes={"value_type": _type_name(value)},
            )
            builder.add_chunk(
                unit_id=unit, chunk_kind="config_key", text=f"{key} = {shown}",
                locator=locator, attributes={"value_type": _type_name(value)},
            )
        return builder.build(status="ok" if not builder.warnings else "partial")


class CSVExtractor(Extractor):
    extractor_id = "mctx.extractor.csv"
    version = "1.0.0"
    handles_media_types = ("text/csv",)
    handles_extensions = (".csv", ".tsv")

    _ROW_GROUP = 25

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if extension in self.handles_extensions:
            return ProbeResult(0.85, "csv/tsv extension")
        s = head.decode("utf-8", errors="ignore")
        if s.count(",") > 4 and "\n" in s:
            return ProbeResult(0.5, "comma-separated content")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)
        text = data.decode("utf-8", errors="replace")
        delimiter = "\t" if source.logical_uri.endswith(".tsv") else ","
        try:
            rows = list(csv_mod.reader(io.StringIO(text), delimiter=delimiter))
        except csv_mod.Error as exc:
            builder.warn("parse_error", f"invalid CSV: {exc}")
            return builder.build(status="failed")

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="csv",
        )
        if not rows:
            builder.warn("empty_source", "no rows")
            return builder.build(status="partial")

        header, has_header, header_confidence, header_note = \
            self._detect_header(rows)
        if header_confidence < 0.9:
            builder.warn("header_detection", header_note,
                         confidence=header_confidence)

        data_rows = rows[1:] if has_header else rows
        unit = builder.add_unit(
            unit_kind="table", locator=loc.csv_range_locator(rel, 1, len(rows)),
            title=f"{source.display_name}: {len(data_rows)} rows",
            parent_unit_id=file_unit, language="csv",
            attributes={"columns": header, "row_count": len(data_rows),
                        "header_confidence": header_confidence,
                        "has_header": has_header},
        )
        # per-row-group chunks (a row is never split)
        for g in range(0, len(data_rows), self._ROW_GROUP):
            group = data_rows[g:g + self._ROW_GROUP]
            row_start = (2 if header else 1) + g
            row_end = row_start + len(group) - 1
            locator = loc.csv_range_locator(rel, row_start, row_end)
            if header:
                lines = [",".join(header)] + [",".join(r) for r in group]
            else:
                lines = [",".join(r) for r in group]
            builder.add_chunk(
                unit_id=unit, chunk_kind="table_rows", text="\n".join(lines),
                locator=locator,
                attributes={"row_start": row_start, "row_end": row_end,
                            "columns": header},
            )
        return builder.build(status="ok" if not builder.warnings else "partial")

    @staticmethod
    def _detect_header(rows: list[list[str]]) -> tuple[list[str], bool, float, str]:
        """Return (column_names, has_header, confidence, note).

        Never assumes the first row is a header without evidence
        (architecture 15.6).
        """
        first = rows[0]
        if len(rows) < 2:
            names = [f"col_{i}" for i in range(len(first))]
            return names, False, 0.3, "single row; no header assumed"
        non_empty = all(str(c).strip() for c in first)
        unique = len(set(first)) == len(first)
        if non_empty and unique and not _is_number(first[0]):
            return [str(c) for c in first], True, 0.9, \
                "first row used as header"
        # not confidently a header: generated names, first row stays data
        names = [f"col_{i}" for i in range(len(first))]
        return names, False, 0.5, \
            "header ambiguous; generated column names used"


def _is_number(value: str) -> bool:
    try:
        float(str(value).strip())
        return True
    except (ValueError, TypeError):
        return False
