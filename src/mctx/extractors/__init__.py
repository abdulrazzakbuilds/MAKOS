"""Built-in extractor registry.

Importing this package registers all built-in extractors. Third parties
register additional extractors via
:mfunc:`mctx.extractors.base.register_extractor` without modifying compiler
internals (FR-EXT-001).
"""

from __future__ import annotations

from .base import (  # noqa: F401
    ExtractOptions,
    Extractor,
    ProbeResult,
    all_extractors,
    register_extractor,
    select_extractor,
)
from .common import BundleBuilder, rel_path  # noqa: F401
from .markdown import MarkdownExtractor
from .python_source import PythonExtractor
from .structured import (
    CSVExtractor,
    JSONExtractor,
    TOMLExtractor,
    YAMLExtractor,
)
from .text import TextExtractor
from .tsjs_source import TSJSExtractor


def register_builtins() -> None:
    for extractor in (
        TextExtractor(),
        MarkdownExtractor(),
        JSONExtractor(),
        YAMLExtractor(),
        TOMLExtractor(),
        CSVExtractor(),
        PythonExtractor(),
        TSJSExtractor(),
    ):
        try:
            register_extractor(extractor)
        except Exception:
            pass  # already registered (import side effect tolerance)


register_builtins()
