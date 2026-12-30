# Contributing to MCTX

Thanks for improving MCTX! This project has an engineering-honesty
contract that all contributions must respect.

## Setup

```bash
git clone <repo> && cd mctx
pip install -e ".[dev]"      # pytest + PyYAML + tiktoken
python -m pytest tests/ -q   # all 90 tests must pass
```

## The non-negotiables (from the engineering contracts)

1. **Never claim performance without measurement.** Any PR that affects
   retrieval, ranking, or packing must run
   `python benchmark/run_benchmark.py --output benchmark/reports/REPORT.md`
   and include the before/after summary in its description. Token-savings
   claims without evidence-recall numbers will not be merged.
2. **Never silently degrade provenance.** Every retrieved item must keep
   source/revision/locator/hash. If your change drops a field, fix it.
3. **Label uncertainty.** Heuristic extractors carry sub-1.0 confidence
   and a standing warning, token counts carry `estimated`/`exact_tokenizer`.
   Do not remove honesty labels to make output look cleaner.
4. **Content-derived ordering only.** Any new ordering that influences
   results must be derived from content (paths, locators), never from
   identity hashes or set-iteration order. See
   docs/DECISIONS/ADR-016-determinism.md. Add a differential test if in
   doubt.
5. **Tests are part of the feature.** New extractor? Golden fixture with
   exact line ranges. New CLI flag? JSON output + exit-code test. Schema
   change? Migration + verify coverage.

## Adding an extractor

Read docs/EXTRACTOR_SDK.md - subclass `Extractor`, build with
`BundleBuilder` (it handles identity, hashing, locator validation),
register, and add fixture tests. Your extractor must pass
`ExtractionBundle.validate()`.

## Pull requests

- Keep PRs focused, link the issue or ADR they implement.
- CI runs the full suite on Python 3.11/3.12/3.13 plus a benchmark
  reproduction, green CI is required.
- Update docs/ and the relevant ADR when behavior changes.

## Reporting security issues

Do not open public issues for vulnerabilities in the gate, see
docs/SECURITY.md for what the gate covers and email the maintainers.
