"""Extractor conformance: golden fixtures with exact expected locators.

Each P0 extractor must produce units/chunks/symbols whose line ranges match
the fixture byte-for-byte (FR-EXT-003, extractor conformance layer of the
verification strategy).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mctx.extractors import all_extractors
from mctx.extractors.base import ExtractOptions
from mctx.hashing import sha256_bytes
from mctx.ir import SourceDescriptor

EX = ExtractOptions()


def make_source(path: str, data: bytes) -> SourceDescriptor:
    return SourceDescriptor(
        logical_uri=f"workspace://ws/root/{path}",
        display_name=Path(path).name,
        media_type=None,
        sha256=sha256_bytes(data),
        size_bytes=len(data),
        source_id="src_test",
        source_revision_id="rev_test",
    )


def extract(path: str, text: str):
    data = text.encode("utf-8")
    ext = path.rsplit(".", 1)[1]
    extractor = None
    head = data[:8192]
    best = 0.0
    for candidate in all_extractors().values():
        result = candidate.probe(head, None, f".{ext}")
        if result.score > best:
            best, extractor = result.score, candidate
    assert extractor is not None, f"no extractor claimed .{ext}"
    return extractor.extract(make_source(path, data), data, EX)


# -- Python (AST: exact by construction) -----------------------------------------


def test_python_extractor_exact_ranges():
    src = (
        '"""Doc."""\n'          # 1
        'import os\n'           # 2
        '\n'                    # 3
        'def add(a, b=1):\n'    # 4
        "    'Add.'\n"          # 5
        '    return a + b\n'    # 6
        '\n'                    # 7
        'class Calc:\n'         # 8
        '    def add(self):\n'  # 9
        '        return 1\n'    # 10
    )
    bundle = extract("calc.py", src)
    units = {u.qualified_name.split(".", 1)[1]: u for u in bundle.units
             if u.unit_kind != "docstring" and u.qualified_name}
    assert units["calc.add"].locator["line_start"] == 4
    assert units["calc.add"].locator["line_end"] == 6
    assert units["calc.Calc"].locator["line_start"] == 8
    assert units["calc.Calc"].locator["line_end"] == 10
    methods = [u for u in bundle.units if u.unit_kind == "method"]
    assert methods[0].locator["line_start"] == 9
    assert methods[0].locator["line_end"] == 10
    sigs = [c for c in bundle.chunks if c.chunk_kind == "symbol_signature"
            and c.unit_id == units["calc.add"].unit_id]
    assert sigs[0].text_content == "def add(a, b = 1)"
    # docstring kept as linked evidence, not fused
    docs = [c for c in bundle.chunks if c.chunk_kind == "docstring"]
    assert any(c.text_content == "Add." for c in docs)
    # imports recorded
    imports = [c for c in bundle.chunks if c.chunk_kind == "import"]
    assert imports and imports[0].text_content == "import os"
    # imports edge to module pseudo-node
    assert any(e.edge_type == "imports" for e in bundle.edges)
    # symbols with full confidence (AST)
    sym = {s.qualified_name.split(".", 1)[1]: s for s in bundle.symbols
          if s.qualified_name}
    assert sym["calc.add"].confidence == 1.0
    assert sym["calc.Calc"].symbol_kind == "class"


def test_python_extractor_syntax_error_falls_back():
    bundle = extract("bad.py", "def broken(:\n    pass\n")
    assert bundle.status == "partial"
    assert any(w.code == "syntax_error" for w in bundle.warnings)
    assert bundle.parse_coverage == 0.0


# -- TS/JS (heuristic: honest confidence, correct common shapes) -----------------


def test_tsjs_extractor_function_and_class():
    src = (
        "import { x } from './x';\n"          # 1
        "\n"                                   # 2
        "export function validate(token: string): Result {\n"  # 3
        "  const parts = token.split('.');\n"  # 4
        "  return { valid: parts.length === 3 };\n"  # 5
        "}\n"                                   # 6
        "\n"                                   # 7
        "export class Handler {\n"             # 8
        "  handle(req: string) {\n"            # 9
        "    return validate(req);\n"          # 10
        "  }\n"                                # 11
        "}\n"                                   # 12
    )
    bundle = extract("token.ts", src)
    units = {u.title: u for u in bundle.units}
    assert units["validate"].locator["line_start"] == 3
    assert units["validate"].locator["line_end"] == 6
    assert units["Handler"].locator["line_start"] == 8
    assert units["Handler"].locator["line_end"] == 12
    methods = [u for u in bundle.units if u.unit_kind == "method"]
    assert methods and methods[0].locator["line_start"] == 9
    assert methods[0].locator["line_end"] == 11
    # heuristic provenance is recorded on symbols with confidence < 1
    for s in bundle.symbols:
        assert s.confidence is not None and s.confidence < 1.0
        assert s.semantic_provider == "heuristic_scanner"
    # imports edge exists
    assert any(e.edge_type == "imports" and
               e.to_node_id == "module:./x" for e in bundle.edges)
    # honesty warning always present
    assert any(w.code == "heuristic_parser" for w in bundle.warnings)


def test_tsjs_extractor_strings_with_braces_do_not_confuse_depth():
    src = (
        "const s = 'function fake() { not real }';\n"  # 1
        "export function real(): number {\n"           # 2
        "  return 1;\n"                                # 3
        "}\n"                                          # 4
    )
    bundle = extract("s.ts", src)
    units = {u.title: u for u in bundle.units}
    assert units["real"].locator["line_start"] == 2
    assert units["real"].locator["line_end"] == 4


def test_tsjs_extractor_parse_coverage_reported():
    # a bare expression statement no matcher classifies (const declarations
    # ARE classified since the constants extractor was added)
    bundle = extract("odd.ts",
                     "window.addEventListener('load', handler);\n")
    assert bundle.parse_coverage is not None
    assert bundle.parse_coverage < 1.0
    assert any(w.code == "partial_classification" for w in bundle.warnings)


def test_tsjs_extractor_constants():
    src = (
        "export const ISSUER = 'acme-api';\n"       # 1
        "export const KEY_ROTATION_DAYS = 30;\n"    # 2
        "const internal = { a: 1,\n  b: 2 };\n"      # 3-4
    )
    bundle = extract("constants.ts", src)
    units = {u.title: u for u in bundle.units if u.unit_kind == "constant"}
    assert "KEY_ROTATION_DAYS" in units
    assert units["KEY_ROTATION_DAYS"].locator["line_start"] == 2
    assert units["ISSUER"].locator["line_end"] == 1
    assert units["internal"].locator["line_end"] == 4
    sym = {s_.name: s_ for s_ in bundle.symbols}
    assert sym["KEY_ROTATION_DAYS"].symbol_kind == "constant"
    # single-line const: exactly one chunk (no duplicate body)
    kinds = [c.chunk_kind for c in bundle.chunks
             if c.unit_id == units["KEY_ROTATION_DAYS"].unit_id]
    assert kinds == ["symbol_signature"]


# -- Markdown ----------------------------------------------------------------------


def test_markdown_extractor_sections_and_tables():
    src = (
        "---\n"                      # 1
        "title: Doc\n"               # 2
        "---\n"                      # 3
        "# Top\n"                    # 4
        "\n"                         # 5
        "Intro.\n"                   # 6
        "\n"                         # 7
        "## Sub\n"                   # 8
        "\n"                         # 9
        "| a | b |\n"                # 10
        "|---|---|\n"                # 11
        "| 1 | 2 |\n"                # 12
        "\n"                         # 13
        "```python\n"                # 14
        "x = 1\n"                    # 15
        "```\n"                      # 16
    )
    bundle = extract("doc.md", src)
    sections = {u.title: u for u in bundle.units if u.unit_kind == "section"}
    assert sections["Top"].locator["line_start"] == 4
    assert sections["Sub"].locator["heading_path"] == ["Top", "Sub"]
    tables = [u for u in bundle.units if u.unit_kind == "table"]
    assert tables and tables[0].locator["line_start"] == 10
    assert tables[0].locator["line_end"] == 12
    assert tables[0].attributes["columns"] == ["a", "b"]
    rows = [c for c in bundle.chunks if c.chunk_kind == "table_row"]
    assert rows and rows[0].text_content == "a=1 | b=2"
    code = [u for u in bundle.units if u.unit_kind == "code_block"]
    assert code and code[0].attributes["fenced"] is True
    fm = [u for u in bundle.units if u.unit_kind == "front_matter"]
    assert fm  # front matter detected


# -- JSON / YAML / TOML ------------------------------------------------------------


def test_json_extractor_key_paths_and_redaction():
    src = ('{"port": 8080, "password": "hunter2", "nested": {"a": 1}}')
    bundle = extract("app.json", src)
    chunks = {c.text_content: c for c in bundle.chunks}
    assert "port = 8080" in chunks
    assert "password = [REDACTED]" in chunks
    assert any(w.code == "value_redacted" for w in bundle.warnings)
    facts = {f.predicate: f for f in bundle.facts}
    assert "config.port" in facts
    assert "config.password" not in facts  # no fact for redacted value


def test_json_extractor_invalid_json_reports_failure():
    bundle = extract("bad.json", "{not json")
    assert bundle.status == "failed"
    assert any(w.code == "parse_error" for w in bundle.warnings)


def test_yaml_extractor_requires_pyyaml():
    src = "service:\n  name: acme\n"
    try:
        import yaml  # noqa: F401
    except ImportError:
        from mctx.extractors.base import ExtractOptions, SourceDescriptor
        from mctx.extractors.structured import YAMLExtractor
        from mctx.hashing import sha256_bytes
        raw = src.encode()
        extractor = YAMLExtractor()
        assert extractor.probe(raw, None, ".yaml").score == 0.0
        desc = SourceDescriptor(
            logical_uri="file:///app.yaml",
            display_name="app.yaml",
            source_kind="yaml",
            media_type="application/yaml",
            sha256=sha256_bytes(raw),
            size_bytes=len(raw),
        )
        bundle = extractor.extract(desc, raw, ExtractOptions())
        assert bundle.status == "failed"
        assert any(w.code == "yaml_unavailable" for w in bundle.warnings)
        # Registry falls back cleanly to plain text when PyYAML is absent
        fallback = extract("app.yaml", src)
        assert fallback.extractor_id != extractor.extractor_id
        return
    bundle = extract("app.yaml", src)
    chunks = [c.text_content for c in bundle.chunks]
    assert any("service = " in c for c in chunks)


def test_toml_extractor():
    src = 'name = "acme"\nport = 8080\n'
    bundle = extract("app.toml", src)
    chunks = [c.text_content for c in bundle.chunks]
    assert 'name = acme' in chunks
    assert "port = 8080" in chunks


# -- CSV ----------------------------------------------------------------------------


def test_csv_extractor_header_and_rows():
    src = "user_id,email\nu_1,a@b.c\nu_2,d@e.f\n"
    bundle = extract("users.csv", src)
    tables = [u for u in bundle.units if u.unit_kind == "table"]
    assert tables
    assert tables[0].attributes["columns"] == ["user_id", "email"]
    assert tables[0].attributes["has_header"] is True
    rows = [c for c in bundle.chunks if c.chunk_kind == "table_rows"]
    assert rows and rows[0].locator["row_start"] == 2
    assert rows[0].locator["row_end"] == 3


def test_csv_extractor_ambiguous_header():
    src = "1,2\n3,4\n"  # numeric first row: not a header
    bundle = extract("nums.csv", src)
    tables = [u for u in bundle.units if u.unit_kind == "table"]
    assert tables[0].attributes["has_header"] is False
    assert tables[0].attributes["columns"] == ["col_0", "col_1"]
    assert any(w.code == "header_detection" for w in bundle.warnings)


# -- plain text ------------------------------------------------------------------------


def test_text_extractor_paragraphs():
    src = "First para.\n\nSecond para line 1\nline 2.\n"
    bundle = extract("notes.txt", src)
    paras = [u for u in bundle.units if u.unit_kind == "paragraph"]
    assert len(paras) == 2
    assert paras[0].locator["line_start"] == 1
    assert paras[0].locator["line_end"] == 1
    assert paras[1].locator["line_start"] == 3
    assert paras[1].locator["line_end"] == 4


# -- every extractor validates its own output (conformance) ----------------------------


def test_all_builtins_validate():
    for extractor_id, extractor in all_extractors().items():
        health = extractor.health_check()
        assert health["healthy"], extractor_id
