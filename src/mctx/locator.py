"""Structured source locators (FORMAT_SPEC 13.7).

A locator must be source-type aware and must never rely on a temporary chunk
array index. Every kind declares its required fields; validation is strict
because locators are the traceability backbone of the whole system
(invariant I-02).
"""

from __future__ import annotations

from typing import Any

from .errors import LocatorError

_KINDS: dict[str, tuple[str, ...]] = {
    # prose / plain text: line and byte range in the original file
    "text_range": ("path", "line_start", "line_end"),
    # code symbol: language-aware structural locator
    "code_symbol": ("path", "qualified_name", "symbol_kind", "line_start", "line_end"),
    # document section identified by heading path (line range also required)
    "document_section": ("path", "heading_path", "line_start", "line_end"),
    # JSON pointer-ish key path
    "json_path": ("path", "json_pointer"),
    "yaml_path": ("path", "yaml_path"),
    "toml_path": ("path", "toml_path"),
    # row range of a delimited text table
    "csv_range": ("path", "row_start", "row_end"),
    # whole file
    "file": ("path",),
}

_OPTIONAL_COMMON = ("byte_start", "byte_end", "encoding", "language", "attributes")

_INT_FIELDS = {"line_start", "line_end", "byte_start", "byte_end", "row_start", "row_end"}


def validate_locator(locator: dict[str, Any]) -> dict[str, Any]:
    """Validate and return a locator; raises :class:`LocatorError` on defect."""
    if not isinstance(locator, dict):
        raise LocatorError("locator must be an object")
    kind = locator.get("kind")
    if kind not in _KINDS:
        raise LocatorError(
            f"unknown locator kind {kind!r}; expected one of {sorted(_KINDS)}",
            details={"kind": kind},
        )
    for field in _KINDS[kind]:
        if field not in locator or locator[field] is None:
            raise LocatorError(
                f"locator kind {kind!r} requires field {field!r}",
                details={"kind": kind, "missing": field},
            )
    for key, value in locator.items():
        if key in _INT_FIELDS:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise LocatorError(
                    f"locator field {key!r} must be a non-negative integer",
                    details={"kind": kind, "field": key},
                )
    # range sanity
    for a, b in (("line_start", "line_end"), ("byte_start", "byte_end"),
                 ("row_start", "row_end")):
        if a in locator and b in locator and locator[b] < locator[a]:
            raise LocatorError(
                f"locator range inverted: {a} > {b}",
                details={"kind": kind, a: locator[a], b: locator[b]},
            )
    if "heading_path" in locator and not isinstance(locator["heading_path"], list):
        raise LocatorError("heading_path must be a list of heading titles")
    return locator


def text_range(
    path: str,
    line_start: int,
    line_end: int,
    byte_start: int | None = None,
    byte_end: int | None = None,
) -> dict[str, Any]:
    loc: dict[str, Any] = {
        "kind": "text_range",
        "path": path,
        "line_start": line_start,
        "line_end": line_end,
        "encoding": "utf-8",
    }
    if byte_start is not None:
        loc["byte_start"] = byte_start
    if byte_end is not None:
        loc["byte_end"] = byte_end
    return validate_locator(loc)


def code_symbol(
    path: str,
    qualified_name: str,
    symbol_kind: str,
    line_start: int,
    line_end: int,
    byte_start: int | None = None,
    byte_end: int | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    loc: dict[str, Any] = {
        "kind": "code_symbol",
        "path": path,
        "qualified_name": qualified_name,
        "symbol_kind": symbol_kind,
        "line_start": line_start,
        "line_end": line_end,
    }
    if byte_start is not None:
        loc["byte_start"] = byte_start
    if byte_end is not None:
        loc["byte_end"] = byte_end
    if language:
        loc["language"] = language
    return validate_locator(loc)


def document_section(
    path: str,
    heading_path: list[str],
    line_start: int,
    line_end: int,
    byte_start: int | None = None,
    byte_end: int | None = None,
) -> dict[str, Any]:
    loc: dict[str, Any] = {
        "kind": "document_section",
        "path": path,
        "heading_path": heading_path,
        "line_start": line_start,
        "line_end": line_end,
    }
    if byte_start is not None:
        loc["byte_start"] = byte_start
    if byte_end is not None:
        loc["byte_end"] = byte_end
    return validate_locator(loc)


def json_pointer_locator(path: str, pointer: str) -> dict[str, Any]:
    return validate_locator({"kind": "json_path", "path": path, "json_pointer": pointer})


def yaml_path_locator(path: str, yaml_path: str) -> dict[str, Any]:
    return validate_locator({"kind": "yaml_path", "path": path, "yaml_path": yaml_path})


def toml_path_locator(path: str, toml_path: str) -> dict[str, Any]:
    return validate_locator({"kind": "toml_path", "path": path, "toml_path": toml_path})


def csv_range_locator(path: str, row_start: int, row_end: int) -> dict[str, Any]:
    return validate_locator(
        {"kind": "csv_range", "path": path, "row_start": row_start, "row_end": row_end}
    )


def file_locator(path: str) -> dict[str, Any]:
    return validate_locator({"kind": "file", "path": path})
