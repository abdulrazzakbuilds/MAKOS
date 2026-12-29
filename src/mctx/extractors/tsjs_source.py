"""TypeScript/JavaScript extractor - honest structural heuristics.

IMPORTANT - read this before trusting the output (the "academic honesty"
label for this extractor):

This extractor does NOT run a TypeScript/JavaScript compiler or tree-sitter.
It is a deterministic structural scanner built on a string/comment-aware
brace matcher plus statement-head pattern matching. It is accurate for the
common shapes of TS/JS source (functions, classes with methods, arrow-const
exports, interfaces, type aliases, enums, imports/exports), and every unit
it emits carries ``provenance="parser_heuristic"`` and a confidence below
1.0. Constructs it cannot classify are counted and reported via
``parse_coverage`` and bundle warnings - never silently dropped from the
statistics.

Known limitations (documented, deliberate):
* nested functions inside function bodies are not extracted as units
  (only top-level declarations and class members are);
* overloads and decorators are best-effort;
* statements are located by line extents from brace matching - a statement
  whose body braces live inside a template literal hole (``${}`` nesting)
  can confuse extent computation (rare; the scanner is string-aware which
  covers the common cases);
* ``export default`` of an expression is recorded in the outline only.

The upgrade path is the tree-sitter adapter slot documented in
EXTRACTOR_SDK.md; the IR contract does not change when it is installed.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

from .. import locator as loc
from ..ir import SourceDescriptor
from .base import ExtractOptions, Extractor, ProbeResult
from .common import BundleBuilder, rel_path

_IMPORT_RE = re.compile(
    r"^\s*(?:import|export)\s+(?:type\s+)?(?:[\w{}\s,*$]+?\s+from\s+)?['\"]([^'\"]+)['\"]"
)
_SIDE_EFFECT_IMPORT_RE = re.compile(r"^\s*import\s+['\"]([^'\"]+)['\"]")
_FUNC_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?(?:declare\s+)?(async\s+)?function\s*\*?\s*"
    r"([A-Za-z_$][\w$]*)\s*"
)
_CLASS_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"
)
_INTERFACE_RE = re.compile(r"^\s*(export\s+)?interface\s+([A-Za-z_$][\w$]*)")
_TYPE_RE = re.compile(r"^\s*(export\s+)?type\s+([A-Za-z_$][\w$]*)\s*[=<]")
_ENUM_RE = re.compile(r"^\s*(export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")
_ARROW_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
    r"(?::\s*[^=]+?=)?\s*(?:async\s*)?\("
)
_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|readonly|abstract|override|async)\s+)*"
    r"([A-Za-z_$][\w$]*)\s*(?:<[^<>]*>)?\s*\("
)
# exported/unexported const declarations (config values, injectables);
# deliberately NOT matching const inside functions (top-level scan only)
_CONST_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?(?:const|let|var)\s+"
    r"([A-Za-z_$][\w$]*)\s*(?::\s*[^=]+?)?\s*="
)

_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "function",
    "constructor", "get", "set", "static", "async", "await", "new",
    "delete", "typeof", "void", "do", "else", "try", "finally", "throw",
    "case", "break", "continue", "export", "import", "class", "interface",
}


@dataclass(frozen=True)
class _CodeRegion:
    start: int  # offset in original text
    text: str


class _Scanner:
    """Splits source into code vs. literal/comment regions so brace matching
    ignores braces inside strings, templates and comments. Deterministic."""

    def __init__(self, text: str):
        self.text = text
        self.regions: list[_CodeRegion] = []
        self._run()

    def _run(self) -> None:
        i, n = 0, len(self.text)
        buf: list[str] = []
        buf_start = 0
        flush = lambda end: self.regions.append(_CodeRegion(buf_start, "".join(buf)))  # noqa: E731

        while i < n:
            c = self.text[i]
            two = self.text[i:i + 2]
            if two == "//":
                if buf:
                    flush(i)
                    buf = []
                j = self.text.find("\n", i)
                j = n if j == -1 else j
                i = j
                buf_start = i
            elif two == "/*":
                if buf:
                    flush(i)
                    buf = []
                j = self.text.find("*/", i + 2)
                j = n if j == -1 else j + 2
                i = j
                buf_start = i
            elif c in ("'", '"'):
                if buf:
                    flush(i)
                    buf = []
                j = i + 1
                while j < n:
                    if self.text[j] == "\\":
                        j += 2
                        continue
                    if self.text[j] == c or self.text[j] == "\n":
                        j += 1
                        break
                    j += 1
                i = j
                buf_start = i
            elif c == "`":
                if buf:
                    flush(i)
                    buf = []
                j = i + 1
                while j < n:
                    if self.text[j] == "\\":
                        j += 2
                        continue
                    if self.text[j] == "`":
                        j += 1
                        break
                    j += 1
                i = j
                buf_start = i
            else:
                if not buf:
                    buf_start = i
                buf.append(c)
                i += 1
        if buf:
            flush(n)

    def block_end(self, open_pos: int) -> int | None:
        """Offset just past the ``}`` matching the ``{`` at ``open_pos``."""
        depth = 0
        started = False
        for region in self.regions:
            k0 = 0
            if region.start <= open_pos < region.start + len(region.text):
                k0 = open_pos - region.start
            elif region.start + len(region.text) <= open_pos:
                continue
            for k in range(k0, len(region.text)):
                ch = region.text[k]
                pos = region.start + k
                if ch == "{":
                    if pos == open_pos:
                        started = True
                        depth = 1
                    elif started:
                        depth += 1
                elif ch == "}" and started:
                    depth -= 1
                    if depth == 0:
                        return pos + 1
        return None

    def first_code_char(self, from_offset: int, chars: str) -> tuple[int, str] | None:
        """First occurrence of any of ``chars`` in code at/after offset."""
        best: tuple[int, str] | None = None
        for region in self.regions:
            if region.start + len(region.text) <= from_offset:
                continue
            k0 = max(from_offset - region.start, 0)
            for k in range(k0, len(region.text)):
                if region.text[k] in chars:
                    pos = region.start + k
                    if best is None or pos < best[0]:
                        best = (pos, region.text[k])
                    break
            if best is not None:
                break
        return best

    def depth_at_offsets(self, line_starts: list[int]) -> list[int]:
        """Brace depth at the start of each line (string/comment aware)."""
        depths = [0] * len(line_starts)
        depth = 0
        line_idx = 0
        for region in self.regions:
            for k, ch in enumerate(region.text):
                pos = region.start + k
                while line_idx + 1 < len(line_starts) and \
                        line_starts[line_idx + 1] <= pos:
                    line_idx += 1
                    depths[line_idx] = depth
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
        # fill any lines never crossed (empty trailing lines)
        for i in range(len(depths)):
            if depths[i] == 0 and i > 0:
                pass
        return depths


class TSJSExtractor(Extractor):
    extractor_id = "mctx.extractor.tsjs_heuristic"
    version = "1.0.0"
    handles_media_types = ("text/typescript", "text/javascript",
                           "application/typescript", "application/javascript")
    handles_extensions = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if extension in self.handles_extensions:
            return ProbeResult(0.9, "ts/js extension")
        return ProbeResult(0.0)

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        text = data.decode("utf-8", errors="replace")
        rel = rel_path(source.logical_uri)
        lang = "typescript" if rel.endswith((".ts", ".tsx")) else "javascript"
        builder = BundleBuilder(source, self.extractor_id, self.version, options)
        lines = text.splitlines(keepends=True)
        line_starts = [0]
        for line in lines:
            line_starts.append(line_starts[-1] + len(line.encode("utf-8")))
        scanner = _Scanner(text)
        module = _module_name(rel)
        line_depths = scanner.depth_at_offsets(line_starts)

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language=lang, qualified_name=module,
            text=text, attributes={"parse": "heuristic_scanner"},
        )

        classified = 0
        total_stmts = 0
        outline: list[str] = []
        public: list[str] = []
        class_units: dict[str, str] = {}

        i = 0
        n = len(lines)
        while i < n:
            stripped = lines[i].strip()
            if (not stripped or stripped.startswith("//") or
                    stripped.startswith("*") or stripped.startswith("/*")):
                i += 1
                continue
            total_stmts += 1
            head_offset = line_starts[i]
            line = lines[i]

            # --- imports / re-exports -------------------------------------
            m_imp = _IMPORT_RE.match(line) or _SIDE_EFFECT_IMPORT_RE.match(line)
            if m_imp:
                j = i
                while j < n and not _import_done(lines[j]):
                    j += 1
                stmt = "".join(lines[i:j + 1]).rstrip("\n")
                module_ref = m_imp.group(1)
                locator = loc.code_symbol(rel, stmt[:60], "import",
                                          i + 1, j + 1, language=lang)
                unit = builder.add_unit(
                    unit_kind="import", locator=locator, title=stmt[:80],
                    parent_unit_id=file_unit, text=stmt,
                )
                cid = builder.add_chunk(unit_id=unit, chunk_kind="import",
                                        text=stmt, locator=locator)
                builder.add_edge(
                    from_node_id=file_unit, to_node_id=f"module:{module_ref}",
                    edge_type="imports", provenance_type="parser_heuristic",
                    evidence_chunk_id=cid, confidence=0.9,
                    attributes={"import": module_ref},
                )
                outline.append(stmt[:110])
                classified += 1
                i = j + 1
                continue

            # --- declarations ----------------------------------------------
            matchers = (
                (_FUNC_RE, "function", 0.8, 3),
                (_CLASS_RE, "class", 0.8, 2),
                (_INTERFACE_RE, "interface", 0.75, 2),
                (_ENUM_RE, "enum", 0.75, 2),
            )
            matched = False
            for regex, kind, conf, name_group in matchers:
                m = regex.match(line)
                if not m:
                    continue
                name = m.group(name_group)
                end_line = self._stmt_end_line(scanner, text, head_offset,
                                               line_starts, lines, i)
                unit = self._emit_symbol(
                    builder, rel, file_unit, module, name, kind,
                    i + 1, end_line, lines, lang, outline, public, conf,
                    is_export="export" in line,
                )
                if kind == "class":
                    class_units[name] = unit
                    self._class_members(
                        builder, scanner, text, lines, line_starts,
                        line_depths, rel, file_unit, module, name,
                        i + 1, end_line, lang, outline,
                    )
                classified += 1
                i = max(end_line, i + 1)
                matched = True
                break
            if matched:
                continue

            # --- arrow-function consts --------------------------------------
            m = _ARROW_RE.match(line)
            if m:
                name = m.group(2)
                end_line = self._stmt_end_line(scanner, text, head_offset,
                                               line_starts, lines, i)
                qname = f"{module}.{name}"
                locator = loc.code_symbol(rel, qname, "function",
                                          i + 1, end_line, language=lang)
                body = _segment(lines, i + 1, end_line)
                unit = builder.add_unit(
                    unit_kind="function", locator=locator, title=name,
                    qualified_name=qname, parent_unit_id=file_unit,
                    language=lang, text=body,
                    attributes={"provenance": "parser_heuristic", "arrow": True},
                )
                builder.add_symbol(
                    unit_id=unit, name=name, symbol_kind="function",
                    qualified_name=qname, language=lang,
                    signature=line.strip()[:250], confidence=0.6,
                    semantic_provider="heuristic_scanner",
                )
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                                  text=line.strip(), locator=locator)
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_body",
                                  text=body, locator=locator)
                outline.append(line.strip()[:110])
                if "export" in line:
                    public.append(name)
                classified += 1
                i = max(end_line, i + 1)
                continue

            # --- const/let/var declarations (config values, injectables) ------
            m = _CONST_RE.match(line)
            if m:
                name = m.group(2)
                end_line = self._stmt_end_line(scanner, text, head_offset,
                                               line_starts, lines, i)
                qname = f"{module}.{name}"
                locator = loc.code_symbol(rel, qname, "constant",
                                          i + 1, end_line, language=lang)
                body = _segment(lines, i + 1, end_line)
                unit = builder.add_unit(
                    unit_kind="constant", locator=locator, title=name,
                    qualified_name=qname, parent_unit_id=file_unit,
                    language=lang, text=body,
                    attributes={"provenance": "parser_heuristic",
                                "exported": "export" in line},
                )
                builder.add_symbol(
                    unit_id=unit, name=name, symbol_kind="constant",
                    qualified_name=qname, language=lang,
                    signature=line.strip()[:250], confidence=0.75,
                    semantic_provider="heuristic_scanner",
                )
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                                  text=line.strip(), locator=locator)
                # single-line constants: body would equal the signature and
                # produce a duplicate deterministic chunk_id - emit one chunk
                if body.strip() != line.strip():
                    builder.add_chunk(unit_id=unit, chunk_kind="symbol_body",
                                      text=body, locator=locator)
                outline.append(("export " if "export" in line else "") +
                               line.strip()[:110])
                if "export" in line:
                    public.append(name)
                classified += 1
                i = max(end_line, i + 1)
                continue

            # --- type aliases -------------------------------------------------
            m = _TYPE_RE.match(line)
            if m:
                name = m.group(2)
                end_line = self._stmt_end_line(scanner, text, head_offset,
                                               line_starts, lines, i)
                qname = f"{module}.{name}"
                locator = loc.code_symbol(rel, qname, "type",
                                          i + 1, end_line, language=lang)
                unit = builder.add_unit(
                    unit_kind="type_alias", locator=locator, title=name,
                    qualified_name=qname, parent_unit_id=file_unit,
                    language=lang, text=_segment(lines, i + 1, end_line),
                    attributes={"provenance": "parser_heuristic"},
                )
                builder.add_symbol(
                    unit_id=unit, name=name, symbol_kind="type",
                    qualified_name=qname, language=lang,
                    signature=line.strip()[:250], confidence=0.7,
                    semantic_provider="heuristic_scanner",
                )
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                                  text=line.strip(), locator=locator)
                outline.append(line.strip()[:110])
                classified += 1
                i = max(end_line, i + 1)
                continue

            # --- unclassified: skip whole statement extent ------------------
            end_line = self._stmt_end_line(scanner, text, head_offset,
                                           line_starts, lines, i)
            i = max(end_line, i + 1)

        if outline:
            builder.add_chunk(
                unit_id=file_unit, chunk_kind="file_outline",
                text="\n".join(outline), locator=loc.file_locator(rel),
                attributes={"exports": public[:50]},
            )
        coverage = (classified / total_stmts) if total_stmts else 1.0
        if coverage < 0.9:
            builder.warn(
                "partial_classification",
                f"heuristic scanner classified {classified}/{total_stmts} "
                "top-level statements",
                coverage=round(coverage, 3),
            )
        builder.warn(
            "heuristic_parser",
            "TS/JS extraction uses a structural heuristic scanner, not a "
            "compiler AST; confidence values are below 1.0 by design",
        )
        return builder.build(status="ok", parse_coverage=round(coverage, 3))

    # -- helpers ---------------------------------------------------------------

    def _stmt_end_line(self, scanner, text, head_offset, line_starts, lines,
                       line_idx) -> int:
        """1-based end line of the statement starting at ``head_offset``:
        matching brace block, else first ';' at/after head, else this line."""
        found = scanner.first_code_char(head_offset, "{;")
        if found is None:
            return line_idx + 1
        pos, ch = found
        if ch == "{":
            end = scanner.block_end(pos)
            if end is None:
                return len(lines)
            # include a trailing ';' on the same line if present
            nxt = scanner.first_code_char(end, ";")
            if nxt is not None and nxt[0] - end < 4:
                end = nxt[0] + 1
            return _line_of_offset(line_starts, end)
        return _line_of_offset(line_starts, pos + 1)

    def _emit_symbol(self, builder, rel, file_unit, module, name, kind,
                     start_line, end_line, lines, lang, outline, public, conf,
                     is_export):
        qname = f"{module}.{name}"
        locator = loc.code_symbol(rel, qname, kind, start_line, end_line,
                                  language=lang)
        body = _segment(lines, start_line, end_line)
        header = lines[start_line - 1].strip()
        unit = builder.add_unit(
            unit_kind=kind, locator=locator, title=name, qualified_name=qname,
            parent_unit_id=file_unit, language=lang, text=body,
            attributes={"provenance": "parser_heuristic",
                        "exported": bool(is_export)},
        )
        builder.add_symbol(
            unit_id=unit, name=name, symbol_kind=kind, qualified_name=qname,
            language=lang, signature=header[:300], confidence=conf,
            semantic_provider="heuristic_scanner",
        )
        builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                          text=header, locator=locator)
        builder.add_chunk(unit_id=unit, chunk_kind="symbol_body", text=body,
                          locator=locator)
        outline.append(("export " if is_export else "") + header[:110])
        if is_export:
            public.append(name)
        return unit

    def _class_members(self, builder, scanner, text, lines, line_starts,
                       line_depths, rel, file_unit, module, class_name,
                       start_line, end_line, lang, outline):
        """Extract method-like members of a class block using the
        string-aware depth map (depth 1 == directly inside the class body)."""
        class_unit = None
        for u in builder.units:
            if u.unit_kind == "class" and u.title == class_name:
                class_unit = u.unit_id
                break
        i = start_line  # 0-based index of the line AFTER the class head
        while i < min(end_line, len(lines)):
            line = lines[i]
            depth_here = line_depths[i] if i < len(line_depths) else 0
            m = _METHOD_RE.match(line)
            if m and depth_here == 1 and m.group(1) not in _KEYWORDS:
                name = m.group(1)
                head_offset = line_starts[i]
                mend = self._stmt_end_line(scanner, text, head_offset,
                                           line_starts, lines, i)
                qname = f"{module}.{class_name}.{name}"
                locator = loc.code_symbol(rel, qname, "method", i + 1, mend,
                                          language=lang)
                unit = builder.add_unit(
                    unit_kind="method", locator=locator, title=name,
                    qualified_name=qname, parent_unit_id=class_unit,
                    language=lang, text=_segment(lines, i + 1, mend),
                    attributes={"provenance": "parser_heuristic",
                                "class": class_name},
                )
                builder.add_symbol(
                    unit_id=unit, name=name, symbol_kind="method",
                    qualified_name=qname, language=lang,
                    signature=line.strip()[:250], confidence=0.6,
                    semantic_provider="heuristic_scanner",
                )
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_signature",
                                  text=line.strip(), locator=locator)
                builder.add_chunk(unit_id=unit, chunk_kind="symbol_body",
                                  text=_segment(lines, i + 1, mend),
                                  locator=locator)
                outline.append(f"  {line.strip()[:108]}")
                i = max(mend, i + 1)
            else:
                i += 1


def _import_done(line: str) -> bool:
    s = line.rstrip()
    if ";" in s:
        return True
    # multi-line brace import closes when braces balance and 'from' seen
    if " from " in s or s.rstrip().endswith("}"):
        return line.count("{") <= line.count("}")
    return s.endswith("'") or s.endswith('"') or s.endswith("}")


def _module_name(rel: str) -> str:
    no_ext = rel
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        if no_ext.endswith(ext):
            no_ext = no_ext[: -len(ext)]
            break
    return no_ext.replace("/", ".")


def _line_of_offset(line_starts: list[int], offset: int) -> int:
    return bisect.bisect_right(line_starts, offset - 1)


def _segment(lines: list[str], start_line: int, end_line: int) -> str:
    end = min(end_line, len(lines))
    if start_line - 1 >= end:
        return ""
    return "".join(lines[start_line - 1:end]).rstrip("\n")
