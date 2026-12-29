"""Plain-text extractor: paragraph units with exact line locators."""

from __future__ import annotations

from .. import locator as loc
from ..ir import SourceDescriptor
from .base import ExtractOptions, Extractor, ProbeResult
from .common import BundleBuilder, rel_path


class TextExtractor(Extractor):
    extractor_id = "mctx.extractor.plaintext"
    version = "1.0.0"
    handles_media_types = ("text/plain",)
    handles_extensions = (".txt", ".log", ".text", ".rst")

    def probe(self, head: bytes, media_hint: str | None, extension: str) -> ProbeResult:
        if b"\x00" in head:
            return ProbeResult(0.0, "NUL byte suggests binary")
        try:
            head.decode("utf-8")
        except UnicodeDecodeError:
            return ProbeResult(0.0, "not valid utf-8")
        score = 0.0
        if media_hint == "text/plain":
            score = 0.9
        if extension in self.handles_extensions:
            score = max(score, 0.8)
        return ProbeResult(score if score else 0.25, "plain text fallback")

    def extract(self, source: SourceDescriptor, data: bytes,
                options: ExtractOptions):
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        rel = rel_path(source.logical_uri)
        builder = BundleBuilder(source, self.extractor_id, self.version, options)

        file_unit = builder.add_unit(
            unit_kind="file",
            locator=loc.file_locator(rel),
            title=source.display_name,
            text=text,
            attributes={"line_count": len(lines)},
        )

        para: list[tuple[int, str]] = []
        for i, line in enumerate(lines):
            if line.strip() == "":
                if para:
                    self._emit(builder, para, rel, file_unit)
                    para = []
            else:
                para.append((i, line))
        if para:
            self._emit(builder, para, rel, file_unit)

        if not builder.chunks:
            builder.warn("empty_source", "no paragraphs found")
        return builder.build(status="ok" if builder.chunks else "partial")

    @staticmethod
    def _emit(builder: BundleBuilder, para: list[tuple[int, str]], rel: str,
              file_unit: str) -> None:
        text = "".join(line for _, line in para).rstrip("\n")
        if not text.strip():
            return
        start_line = para[0][0] + 1  # 1-based, inclusive
        end_line = para[-1][0] + 1
        locator = loc.text_range(rel, start_line, end_line)
        title = text[:60] + ("..." if len(text) > 60 else "")
        unit = builder.add_unit(
            unit_kind="paragraph", locator=locator, title=title,
            parent_unit_id=file_unit, text=text,
        )
        builder.add_chunk(
            unit_id=unit, chunk_kind="paragraph", text=text, locator=locator
        )
