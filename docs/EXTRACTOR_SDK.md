# MCTX Extractor SDK

How to add a new source-type extractor without touching compiler internals
(FR-EXT-001). The full plugin contract lives in
`src/mctx/extractors/base.py`.

## Contract

```python
from mctx.extractors.base import Extractor, ExtractOptions, ProbeResult
from mctx.extractors.common import BundleBuilder, rel_path


class INIExtractor(Extractor):
    extractor_id = "acme.extractor.ini"       # namespaced, unique
    version = "1.0.0"                          # bump to invalidate revisions
    handles_media_types = ("text/ini",)
    handles_extensions = (".ini", ".cfg")

    def probe(self, head, media_hint, extension) -> ProbeResult:
        # cheap, deterministic, side-effect free; combine content signature
        # with extension (extension alone is never sufficient)
        if extension in self.handles_extensions:
            return ProbeResult(0.85, "ini extension")
        return ProbeResult(0.0)

    def extract(self, source, data, options):
        from mctx import locator as loc
        builder = BundleBuilder(source, self.extractor_id, self.version,
                                options)
        rel = rel_path(source.logical_uri)
        file_unit = builder.add_unit(
            unit_kind="file", locator=loc.file_locator(rel),
            title=source.display_name, language="ini")
        # ... parse data, add_unit / add_chunk / add_symbol / add_edge ...
        return builder.build(status="ok", parse_coverage=1.0)
```

Register it:

```python
from mctx.extractors import register_extractor
register_extractor(INIExtractor())
```

The compiler discovers it automatically on the next `compile` — the
extractor id/version/config fingerprint become part of revision identity,
so changing any of them triggers re-extraction of affected sources.

## Rules (from the engineering contracts)

1. `probe` must be cheap, deterministic and side-effect free.
2. `extract` must not mutate source data, must not touch the artifact, and
   must finish under the caller's resource limits.
3. Output must pass `ExtractionBundle.validate()` — `BundleBuilder` handles
   identity, hashing and locator validation for you.
4. Declare provenance honestly:
   - exact/AST parsing → confidence `1.0`, provider like `"ast"`;
   - heuristic parsing → confidence `< 1.0`, provider like
     `"heuristic_scanner"`, and emit a standing warning.
5. Emit `parse_coverage` when you can measure it; emit warnings for skipped
   regions instead of silently dropping them.
6. Secrets: never store values under sensitive key names — redact and warn
   (see `SENSITIVE_KEY_RE` in `mctx/security.py`); real credential material
   should make `probe`/gate block the file instead.

## Built-in extractors and their honesty labels

| extractor | method | confidence | notes |
|---|---|---|---|
| `mctx.extractor.plaintext` | paragraph split | 1.0 structural | exact line locators |
| `mctx.extractor.markdown` | line-based structural parse | 1.0 structural | headings/sections/tables/code fences/front matter |
| `mctx.extractor.json` | `json` (stdlib) | 1.0 | key-path locators, sensitive-value redaction, duplicate/truncation warnings |
| `mctx.extractor.yaml` | PyYAML `safe_load` (optional extra) | 1.0 | key-path locators; unsupported (status `failed`, visible) without PyYAML |
| `mctx.extractor.toml` | `tomllib` (stdlib) | 1.0 | key-path locators (no line info from tomllib — documented) |
| `mctx.extractor.csv` | `csv` (stdlib) | 1.0 | explicit header detection with confidence + warning; rows never split |
| `mctx.extractor.python_ast` | stdlib `ast` | **1.0 exact** | signatures, docstrings as linked units, imports → edges, exports |
| `mctx.extractor.tsjs_heuristic` | string-aware brace scanner + statement patterns | 0.5–0.9 | see below |

### TS/JS heuristic scanner — exact limitations

It is **not** a compiler. It extracts: imports/re-exports (with edges),
`function` declarations, classes and their methods, `interface`/`type`/
`enum`, arrow-function consts, `export default` markers, and file outlines.
It does **not** extract: nested functions, overloads, decorators (best
effort), or any semantic resolution. `parse_coverage` reports the fraction
of top-level statements classified; unclassified statements are counted,
never hidden. Every unit carries `attributes.provenance =
"parser_heuristic"` and retrieval results from TS/JS units include a
standing warning in the bundle.

**Upgrade path (ADR-013):** a tree-sitter-based extractor can be registered
under a new `extractor_id` (e.g. `mctx.extractor.tsjs_treesitter`); because
extractor identity is part of revision identity, deploying it re-extracts
TS/JS sources cleanly with confidence 1.0, without format changes.
