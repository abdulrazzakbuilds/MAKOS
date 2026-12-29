"""Python source extractor - real AST parsing via the stdlib ``ast`` module.

This is exact, deterministic parsing (not a heuristic): line ranges come
from AST node positions, signatures are rendered from the AST, and
docstrings are kept as *linked* evidence rather than fused into code.

Extracts (architecture 15.4):
* module unit with file locator;
* classes (with bases) and their methods;
* functions and async functions with exact signatures;
* module-level constants;
* imports (as ``imports`` edges with evidence);
* exports (``__all__`` if present, else public top-level names);
* docstrings as separate ``docstring`` units;
* chunk modes: ``symbol_signature``, ``symbol_body``, ``file_outline``.
"""

from __future__ import annotations

import ast

from .. import locator as loc
from ..hashing import sha256_text
from ..ir import SourceDescriptor
from .base import ExtractOptions, Extractor, ProbeResult
from .common import BundleBuilder, rel_path


class PythonExtractor(Extractor):
    extractor_id = "mctx.extractor.python_ast"
    version = "1.0.0"
    handles_media_types = ("text/x-python",)
    handles_extensions = (".py", ".pyi")

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if extension in self.handles_extensions:
            return ProbeResult(0.9, "python extension")
        if head.startswith(b"#!") and b"python" in head[:80]:
            return ProbeResult(0.85, "python shebang")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        text = data.decode("utf-8", errors="replace")
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)

        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            builder.warn("syntax_error",
                         f"file does not parse: {exc.msg} (line {exc.lineno})")
            # fall back: store whole file as one chunk so it stays searchable
            return self._fallback(builder, source, text, rel)

        # byte offset table: line number -> byte offset (1-based lines)
        all_lines = text.splitlines(keepends=True)
        line_starts = [0]
        for line in all_lines:
            line_starts.append(line_starts[-1] + len(line.encode("utf-8")))

        def byte_of(line: int, col: int = 0) -> int:
            if line < 1 or line > len(all_lines):
                return line_starts[-1]
            return (line_starts[line - 1] +
                    len(all_lines[line - 1][:col].encode("utf-8")))

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="python",
            qualified_name=_module_name(rel), text=text,
            attributes={"parse": "ast"},
        )

        outline_lines: list[str] = []
        public_names: list[str] = []
        import_units: list[tuple[str, str]] = []  # (unit_id, module)

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._function(builder, node, rel, file_unit, text, byte_of,
                               _module_name(rel), outline_lines, public_names)
            elif isinstance(node, ast.ClassDef):
                self._class(builder, node, rel, file_unit, text, byte_of,
                            _module_name(rel), outline_lines, public_names)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        self._constant(builder, node, target.id, rel, file_unit,
                                       text, byte_of, outline_lines, public_names)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id.isupper():
                    self._constant(builder, node, node.target.id, rel, file_unit,
                                   text, byte_of, outline_lines, public_names)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                uid = self._import(builder, node, rel, file_unit, text, byte_of,
                                   outline_lines, import_units)

        # exports
        export_names = public_names
        for node in tree.body:
            if (isinstance(node, ast.Assign) and
                    any(isinstance(t, ast.Name) and t.id == "__all__"
                        for t in node.targets)):
                try:
                    export_names = [e.value for e in node.value.elts  # type: ignore
                                    if isinstance(e, ast.Constant)]
                except Exception:
                    pass
        builder.update_unit(file_unit, attributes={"exports": export_names[:200]})

        # edges: module imports module
        for uid, module in import_units:
            target_module = _resolve_import(module, rel)
            builder.add_edge(
                from_node_id=file_unit,
                to_node_id=f"module:{target_module}",
                edge_type="imports",
                provenance_type="parser_derived",
                evidence_chunk_id=None,
                confidence=0.95,
                attributes={"import": module},
            )

        # file outline chunk (compact map of the file)
        if outline_lines:
            builder.add_chunk(
                unit_id=file_unit, chunk_kind="file_outline",
                text="\n".join(outline_lines),
                locator=loc.file_locator(rel),
                attributes={"exports": export_names[:50]},
            )
        return builder.build(status="ok", parse_coverage=1.0)

    # -- node handlers ---------------------------------------------------------

    def _function(self, builder, node, rel, file_unit, text, byte_of,
                  module_qname, outline, public, owner: str | None = None):
        name = node.name
        qname = f"{owner}.{name}" if owner else f"{module_qname}.{name}"
        sig = _render_signature(node)
        locator = loc.code_symbol(rel, qname, "function",
                                  node.lineno, node.end_lineno or node.lineno,
                                  byte_start=byte_of(node.lineno, node.col_offset),
                                  byte_end=byte_of(node.end_lineno or node.lineno,
                                                   node.end_col_offset or 0),
                                  language="python")
        body_text = _segment(text, node.lineno, node.end_lineno)
        unit = builder.add_unit(
            unit_kind="method" if owner else "function",
            locator=locator, title=name, qualified_name=qname,
            parent_unit_id=owner_unit(builder) if owner else file_unit,
            language="python", text=body_text,
            attributes={"is_async": isinstance(node, ast.AsyncFunctionDef),
                        "decorators": _decorators(node)},
        )
        builder.add_symbol(
            unit_id=unit, name=name,
            symbol_kind="method" if owner else "function",
            qualified_name=qname, language="python", signature=sig,
            confidence=1.0, semantic_provider="ast",
        )
        # signature chunk (compact)
        builder.add_chunk(
            unit_id=unit, chunk_kind="symbol_signature", text=sig,
            locator=locator, attributes={"async": isinstance(node, ast.AsyncFunctionDef)},
        )
        # body chunk (exact)
        builder.add_chunk(
            unit_id=unit, chunk_kind="symbol_body", text=body_text,
            locator=locator,
        )
        # docstring as linked evidence
        doc = ast.get_docstring(node)
        if doc:
            doc_loc = loc.code_symbol(rel, f"{qname}.__doc__", "docstring",
                                      node.lineno, node.body[0].end_lineno
                                      or node.lineno)
            doc_unit = builder.add_unit(
                unit_kind="docstring", locator=doc_loc, title=f"{name} docstring",
                parent_unit_id=unit, language="python", text=doc,
            )
            builder.add_chunk(unit_id=doc_unit, chunk_kind="docstring", text=doc,
                              locator=doc_loc)
        outline.append(f"{'  ' if owner else ''}{sig}")
        if not owner and not name.startswith("_"):
            public.append(name)
        return unit

    def _class(self, builder, node, rel, file_unit, text, byte_of, module_qname,
               outline, public):
        name = node.name
        qname = f"{module_qname}.{name}"
        bases = [ast.unparse(b) for b in node.bases]
        locator = loc.code_symbol(rel, qname, "class",
                                  node.lineno, node.end_lineno or node.lineno,
                                  byte_start=byte_of(node.lineno, node.col_offset),
                                  byte_end=byte_of(node.end_lineno or node.lineno,
                                                   node.end_col_offset or 0),
                                  language="python")
        body_text = _segment(text, node.lineno, node.end_lineno)
        unit = builder.add_unit(
            unit_kind="class", locator=locator, title=name, qualified_name=qname,
            parent_unit_id=file_unit, language="python", text=body_text,
            attributes={"bases": bases,
                        "decorators": _decorators(node)},
        )
        class_header = f"class {name}({', '.join(bases)})" if bases else f"class {name}"
        builder.add_symbol(
            unit_id=unit, name=name, symbol_kind="class", qualified_name=qname,
            language="python", signature=class_header, confidence=1.0,
            semantic_provider="ast",
        )
        builder.add_chunk(
            unit_id=unit, chunk_kind="symbol_signature", text=class_header,
            locator=locator, attributes={"bases": bases},
        )
        builder.add_chunk(unit_id=unit, chunk_kind="symbol_body", text=body_text,
                          locator=locator)
        outline.append(class_header)
        if not name.startswith("_"):
            public.append(name)
        # methods
        _owner_units.append(unit)
        try:
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self._function(builder, child, rel, file_unit, text, byte_of,
                                   module_qname, outline, public, owner=qname)
        finally:
            _owner_units.pop()
        doc = ast.get_docstring(node)
        if doc:
            doc_loc = loc.code_symbol(rel, f"{qname}.__doc__", "docstring",
                                      node.lineno, node.body[0].end_lineno
                                      or node.lineno)
            doc_unit = builder.add_unit(
                unit_kind="docstring", locator=doc_loc, title=f"{name} docstring",
                parent_unit_id=unit, language="python", text=doc,
            )
            builder.add_chunk(unit_id=doc_unit, chunk_kind="docstring", text=doc,
                              locator=doc_loc)
        return unit

    def _constant(self, builder, node, name, rel, file_unit, text, byte_of,
                  outline, public):
        locator = loc.code_symbol(
            rel, name, "constant", node.lineno, node.end_lineno or node.lineno,
            language="python")
        value_src = ast.unparse(node.value)[:200]
        unit = builder.add_unit(
            unit_kind="constant", locator=locator, title=name,
            qualified_name=name, parent_unit_id=file_unit, language="python",
            text=value_src,
        )
        builder.add_symbol(unit_id=unit, name=name, symbol_kind="constant",
                           language="python", signature=f"{name} = {value_src}",
                           confidence=1.0, semantic_provider="ast")
        builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                          text=f"{name} = {value_src}", locator=locator)
        outline.append(f"{name} = {value_src}")
        if not name.startswith("_"):
            public.append(name)

    def _import(self, builder, node, rel, file_unit, text, byte_of, outline,
                import_units):
        if isinstance(node, ast.ImportFrom):
            module = node.module or "."
            names = [a.name for a in node.names]
            stmt = f"from {module} import {', '.join(names)}"
        else:
            module = node.names[0].name
            names = [a.name for a in node.names]
            stmt = f"import {', '.join(names)}"
        locator = loc.code_symbol(rel, stmt.replace(" ", "_")[:80], "import",
                                  node.lineno, node.end_lineno or node.lineno,
                                  language="python")
        unit = builder.add_unit(
            unit_kind="import", locator=locator, title=stmt,
            parent_unit_id=file_unit, language="python", text=stmt,
        )
        builder.add_chunk(unit_id=unit, chunk_kind="import", text=stmt,
                          locator=locator)
        import_units.append((unit, module))
        outline.append(stmt)
        return unit

    def _fallback(self, builder, source, text, rel):
        unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="python", text=text,
            attributes={"parse": "fallback"},
        )
        builder.add_chunk(unit_id=unit, chunk_kind="file_raw", text=text,
                          locator=loc.file_locator(rel))
        return builder.build(status="partial", parse_coverage=0.0)


# module-level stack for parent wiring during class traversal
_owner_units: list[str] = []


def owner_unit(builder: BundleBuilder) -> str | None:
    return _owner_units[-1] if _owner_units else None


def _module_name(rel: str) -> str:
    no_ext = rel.rsplit(".", 1)[0] if rel.endswith(".py") else rel
    return no_ext.replace("/", ".")


def _render_signature(node) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args: list[str] = []
    a = node.args
    pos = a.posonlyargs + a.args
    defaults: list[ast.expr | None] = [None] * (len(pos) - len(a.defaults)) + \
        list(a.defaults)
    for arg, default in zip(pos, defaults):
        s = arg.arg
        if arg.annotation is not None:
            s += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            s += f" = {ast.unparse(default)}"
        args.append(s)
    if a.vararg:
        s = f"*{a.vararg.arg}"
        if a.vararg.annotation is not None:
            s += f": {ast.unparse(a.vararg.annotation)}"
        args.append(s)
    elif a.kwonlyargs:
        args.append("*")
    for arg, default in zip(a.kwonlyargs, a.kw_defaults):
        s = arg.arg
        if arg.annotation is not None:
            s += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            s += f" = {ast.unparse(default)}"
        args.append(s)
    if a.kwarg:
        s = f"**{a.kwarg.arg}"
        if a.kwarg.annotation is not None:
            s += f": {ast.unparse(a.kwarg.annotation)}"
        args.append(s)
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({', '.join(args)}){ret}"


def _segment(text: str, start_line: int, end_line: int | None) -> str:
    lines = text.splitlines(keepends=True)
    end = end_line or start_line
    return "".join(lines[start_line - 1:end]).rstrip("\n")


def _decorators(node) -> list[str]:
    return [ast.unparse(d) for d in getattr(node, "decorator_list", [])]


def _resolve_import(module: str, rel: str) -> str:
    if module.startswith("."):
        base = _module_name(rel).rsplit(".", 1)[0]
        return (base + module).rstrip(".")
    return module
