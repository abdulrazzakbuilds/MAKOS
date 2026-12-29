"""Markdown extractor.

Implements the chunking policy of the architecture document (15.2):

* headings and heading hierarchy become section units (document_section
  locators carrying the full heading path);
* paragraphs and lists become chunks inside their section;
* fenced code blocks become ``code_block`` units with a language tag;
* GFM pipe tables become ``table`` units with a structured row
  representation in unit attributes plus a readable text view chunk;
* a table row is never split across chunks;
* YAML front matter becomes a ``front_matter`` unit when PyYAML is
  available (otherwise a warning - values stay unparsed text evidence).

All locators are exact line ranges in the original file.
"""

from __future__ import annotations

import re

from .. import locator as loc
from ..ir import SourceDescriptor
from .base import ExtractOptions, Extractor, ProbeResult
from .common import BundleBuilder, rel_path

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^```([\w+-]*)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _looks_like_table_separator(line: str) -> bool:
    return bool(_TABLE_SEP_RE.match(line)) and "-" in line and "|" in line or (
        "-" in line and re.match(r"^\s*\|?[-\s:|]+\|?\s*$", line) is not None
    )


class MarkdownExtractor(Extractor):
    extractor_id = "mctx.extractor.markdown"
    version = "1.0.0"
    handles_media_types = ("text/markdown", "text/x-markdown")
    handles_extensions = (".md", ".markdown", ".mdown")

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if b"\x00" in head:
            return ProbeResult(0.0, "binary")
        try:
            text = head.decode("utf-8")
        except UnicodeDecodeError:
            return ProbeResult(0.0, "not utf-8")
        score = 0.0
        if media_hint in self.handles_media_types:
            score = 0.9
        if extension in self.handles_extensions:
            score = max(score, 0.85)
        # structural sniff
        if _HEADING_RE.search(text):
            score = max(score, 0.7)
        return ProbeResult(score, "markdown")

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)

        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, text=text,
            language="markdown",
        )

        start = 0
        if lines and lines[0].strip() == "---":
            end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"
                        or lines[i].strip() == "..."), None)
            if end:
                self._front_matter(builder, lines[1:end], rel, file_unit, source)
                start = end + 1

        heading_stack: list[tuple[int, str, str]] = []  # (level, title, unit_id)
        n = len(lines)

        # all heading positions in document order
        headings = [
            (k, len(m.group(1)), m.group(2).strip())
            for k in range(start, n)
            if (m := _HEADING_RE.match(lines[k]))
        ]

        # content before the first heading belongs to the file unit
        first_heading = headings[0][0] if headings else n
        if first_heading > start:
            self._section_body(builder, lines, start, first_heading, rel,
                               file_unit, [])

        for idx, (i, level, title) in enumerate(headings):
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            parent = heading_stack[-1][2] if heading_stack else file_unit
            path = [h[1] for h in heading_stack] + [title]
            # section unit spans until the next heading of level <= this one
            section_end = n
            for k in range(i + 1, n):
                m2 = _HEADING_RE.match(lines[k])
                if m2 and len(m2.group(1)) <= level:
                    section_end = k
                    break
            # direct body ends at the next heading of ANY level
            body_end = headings[idx + 1][0] if idx + 1 < len(headings) \
                else section_end
            locator = loc.document_section(rel, path, i + 1, section_end)
            unit = builder.add_unit(
                unit_kind="section", locator=locator, title=title,
                parent_unit_id=parent, language="markdown",
                qualified_name="/".join(path),
                text="\n".join(lines[i:section_end]),
                attributes={"level": level, "heading_path": path},
            )
            heading_stack.append((level, title, unit))
            # section preview chunk: exact source bytes (heading + first
            # part of the body) so structural title matches have something
            # to return and agents can orient before expanding
            preview_lines = lines[i:i + 1] + lines[i + 1:body_end][:6]
            preview = "\n".join(preview_lines).rstrip()
            builder.add_chunk(
                unit_id=unit, chunk_kind="section", text=preview,
                locator=locator,
                attributes={"heading_path": path, "level": level,
                            "preview": True},
            )
            self._section_body(builder, lines, i + 1, body_end, rel, unit,
                               path)

        if not builder.chunks:
            builder.warn("empty_document", "no extractable content")
        return builder.build(status="ok" if not builder.warnings else "partial")

    # -- section body: paragraphs, lists, fences, tables -----------------------

    def _section_body(self, builder: BundleBuilder, lines: list[str],
                      start: int, end: int, rel: str, section_unit: str,
                      heading_path: list[str]) -> None:
        i = start
        n = end
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            fence = _FENCE_RE.match(line)
            if fence:
                j = i + 1
                while j < n and not _FENCE_RE.match(lines[j]):
                    j += 1
                code = "\n".join(lines[i + 1:j])
                locator = loc.text_range(rel, i + 1, min(j, n))
                unit = builder.add_unit(
                    unit_kind="code_block", locator=locator,
                    title=f"code block ({fence.group(1) or 'plain'})",
                    parent_unit_id=section_unit, text=lines[i] + "\n" + code,
                    language=fence.group(1) or None,
                    attributes={"fenced": True},
                )
                builder.add_chunk(
                    unit_id=unit, chunk_kind="code_block",
                    text=lines[i] + "\n" + code + ("\n```" if j < n else ""),
                    locator=locator,
                    attributes={"language": fence.group(1) or ""},
                )
                i = j + 1
                continue
            if line.lstrip().startswith("|") and i + 1 < n and \
                    _looks_like_table_separator(lines[i + 1]):
                j = i + 1
                while j < n and lines[j].lstrip().startswith("|"):
                    j += 1
                self._table(builder, lines, i, j, rel, section_unit, heading_path)
                i = j
                continue
            if _LIST_RE.match(line):
                j = i
                while j < n and (_LIST_RE.match(lines[j]) or
                                 (lines[j].startswith((" ", "\t")) and lines[j].strip())):
                    j += 1
                self._chunk_block(builder, lines, i, max(j - 1, i), rel,
                                  section_unit, "list", heading_path)
                i = j
                continue
            # paragraph: until blank line or structural element
            j = i
            while (j < n and lines[j].strip() and
                   not _HEADING_RE.match(lines[j]) and
                   not _FENCE_RE.match(lines[j]) and
                   not (lines[j].lstrip().startswith("|") and j + 1 < n and
                        _looks_like_table_separator(lines[j + 1]))):
                j += 1
            if j > i:
                self._chunk_block(builder, lines, i, j - 1, rel, section_unit,
                                  "paragraph", heading_path)
                i = j
            else:
                i += 1

    def _chunk_block(self, builder: BundleBuilder, lines: list[str], start: int,
                     end: int, rel: str, section_unit: str, kind: str,
                     heading_path: list[str]) -> None:
        text = "\n".join(lines[start:end + 1]).rstrip()
        if not text.strip():
            return
        locator = loc.text_range(rel, start + 1, end + 1)
        unit = builder.add_unit(
            unit_kind=kind, locator=locator,
            title=text[:60] + ("..." if len(text) > 60 else ""),
            parent_unit_id=section_unit, text=text,
            language="markdown",
        )
        builder.add_chunk(
            unit_id=unit, chunk_kind=kind, text=text, locator=locator,
            attributes={"heading_path": heading_path},
        )

    def _table(self, builder: BundleBuilder, lines: list[str], start: int,
               end: int, rel: str, section_unit: str,
               heading_path: list[str]) -> None:
        header = [c.strip() for c in lines[start].strip().strip("|").split("|")]
        rows = []
        for row_line in lines[start + 2:end]:
            cells = [c.strip() for c in row_line.strip().strip("|").split("|")]
            while len(cells) < len(header):
                cells.append("")
            rows.append(cells[:len(header)])
        locator = loc.text_range(rel, start + 1, end)
        unit = builder.add_unit(
            unit_kind="table", locator=locator,
            title=f"table: {', '.join(header[:4])}{'…' if len(header) > 4 else ''}",
            parent_unit_id=section_unit, text="\n".join(lines[start:end]),
            language="markdown",
            attributes={"columns": header, "row_count": len(rows),
                        "heading_path": heading_path},
        )
        # readable view chunk (whole table; rows are never split)
        builder.add_chunk(
            unit_id=unit, chunk_kind="table", text="\n".join(lines[start:end]),
            locator=locator, attributes={"columns": header,
                                         "heading_path": heading_path},
        )
        # per-row structured chunks for precise evidence
        for r, row in enumerate(rows):
            row_text = " | ".join(f"{h}={v}" for h, v in zip(header, row))
            row_loc = loc.text_range(rel, start + 3 + r, start + 3 + r)
            builder.add_chunk(
                unit_id=unit, chunk_kind="table_row", text=row_text,
                locator=row_loc,
                attributes={"row": r, "heading_path": heading_path},
            )

    def _front_matter(self, builder: BundleBuilder, lines: list[str], rel: str,
                      file_unit: str, source: SourceDescriptor) -> None:
        raw = "\n".join(lines)
        locator = loc.text_range(rel, 1, len(lines) + 2)
        unit = builder.add_unit(
            unit_kind="front_matter", locator=locator, title="front matter",
            parent_unit_id=file_unit, text=raw, language="yaml",
        )
        builder.add_chunk(unit_id=unit, chunk_kind="front_matter", text=raw,
                          locator=locator)
        try:
            import yaml  # optional
            data = yaml.safe_load(raw) or {}
            if isinstance(data, dict):
                for key, value in data.items():
                    builder.add_fact(
                        subject=rel, predicate=f"meta.{key}", value=value,
                        value_type=type(value).__name__,
                        evidence_chunk_id=builder.chunks[-1].chunk_id,
                    )
        except ImportError:
            builder.warn("yaml_unavailable",
                         "PyYAML not installed; front matter stored as raw text")
        except Exception as exc:
            builder.warn("front_matter_parse_error", str(exc))
