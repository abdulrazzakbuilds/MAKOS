"""Identity, hashing, token accounting and IR contract tests."""

from __future__ import annotations

import pytest

from mctx import ids
from mctx.errors import InvalidIRError, LocatorError
from mctx.hashing import canonical_json, sha256_text
from mctx.ir import IR_VERSION, ExtractionBundle, SourceDescriptor
from mctx.locator import validate_locator
from mctx.tokens import ConservativeEstimator, TokenAccountant


def test_source_id_deterministic():
    a = ids.source_id("ws1", "workspace://ws1/a.py")
    b = ids.source_id("ws1", "workspace://ws1/a.py")
    c = ids.source_id("ws1", "workspace://ws1/b.py")
    assert a == b and a != c
    assert a.startswith("src_")


def test_revision_identity_follows_spec_recipe():
    r1 = ids.source_revision_id("src_x", "h1", "ex", "1.0", "cfg")
    r2 = ids.source_revision_id("src_x", "h1", "ex", "1.0", "cfg")
    r3 = ids.source_revision_id("src_x", "h2", "ex", "1.0", "cfg")
    r4 = ids.source_revision_id("src_x", "h1", "ex", "1.1", "cfg")
    assert r1 == r2
    assert len({r1, r3, r4}) == 3  # content, extractor version both matter


def test_chunk_identity_uses_locator_and_hash():
    loc = {"kind": "text_range", "path": "a.md", "line_start": 1,
           "line_end": 2}
    c1 = ids.chunk_id("rev", "ex", "1.0", loc, "hash1")
    c2 = ids.chunk_id("rev", "ex", "1.0", loc, "hash1")
    c3 = ids.chunk_id("rev", "ex", "1.0", loc, "hash2")
    assert c1 == c2 and c1 != c3


def test_canonical_json_stable():
    assert canonical_json({"b": 1, "a": [1, 2]}) == \
        canonical_json({"a": [1, 2], "b": 1})


def test_sha256_text_known_vector():
    assert sha256_text("abc") == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


# -- locators ------------------------------------------------------------------


def test_locator_validation_required_fields():
    with pytest.raises(LocatorError):
        validate_locator({"kind": "text_range", "path": "x"})
    with pytest.raises(LocatorError):
        validate_locator({"kind": "bogus", "path": "x"})
    ok = validate_locator({"kind": "text_range", "path": "x",
                           "line_start": 1, "line_end": 3})
    assert ok["line_end"] == 3
    with pytest.raises(LocatorError):
        validate_locator({"kind": "text_range", "path": "x",
                          "line_start": 5, "line_end": 1})


# -- token accounting honesty (FR-TOK-002) --------------------------------------


def test_estimator_is_labeled_estimated():
    acc = TokenAccountant()  # default = conservative estimator
    assert acc.method == "estimated"
    assert acc.tokenizer_id == "mctx/conservative-estimator-1"
    label = acc.count("hello world")
    assert label.method == "estimated"


def test_estimator_conservative_vs_chars():
    est = ConservativeEstimator()
    text = "def f(x):\n    return x * 2\n" * 20
    assert est.count(text) >= len(text) // 4


def test_tiktoken_adapter_labeled_exact_when_available():
    pytest.importorskip("tiktoken")
    from mctx.tokens import TiktokenAdapter
    acc = TokenAccountant(TiktokenAdapter())
    assert acc.method == "exact_tokenizer"
    assert acc.tokenizer_id == "openai/cl100k_base"
    label = acc.count("hello world, this is a test")
    assert label.count == acc.adapter.count("hello world, this is a test")


def test_margin():
    acc = TokenAccountant(safety_margin_pct=5.0)
    assert acc.margin(6000) == 300


# -- IR contract ----------------------------------------------------------------


def _descriptor():
    return SourceDescriptor(
        logical_uri="workspace://ws/r/a.py", display_name="a.py",
        media_type="text/x-python",
        sha256="a" * 64, size_bytes=10, source_id="src_x",
        source_revision_id="rev_x",
    )


def test_bundle_rejects_wrong_ir_version():
    b = ExtractionBundle(ir_version="9.9.9", source=_descriptor(),
                         extractor_id="e", extractor_version="1",
                         config_fingerprint="f")
    with pytest.raises(InvalidIRError):
        b.validate()


def test_bundle_rejects_chunk_with_foreign_unit():
    b = ExtractionBundle(ir_version=IR_VERSION, source=_descriptor(),
                         extractor_id="e", extractor_version="1",
                         config_fingerprint="f")
    from mctx.ir import EvidenceChunk
    b.chunks.append(EvidenceChunk(
        chunk_id="chk_x", unit_id="missing", chunk_kind="paragraph",
        text_content="x", content_sha256="b" * 64,
        locator={"kind": "file", "path": "a.py"}))
    with pytest.raises(InvalidIRError):
        b.validate()


def test_bundle_rejects_derived_without_derivation():
    from mctx.ir import ContextUnit
    b = ExtractionBundle(ir_version=IR_VERSION, source=_descriptor(),
                         extractor_id="e", extractor_version="1",
                         config_fingerprint="f")
    b.units.append(ContextUnit(
        unit_id="unit_x", unit_kind="section", is_derived=True,
        locator={"kind": "file", "path": "a.py"}, content_sha256="c" * 64))
    with pytest.raises(InvalidIRError):
        b.validate()


def test_bundle_rejects_fact_without_evidence():
    from mctx.ir import FactRecord
    b = ExtractionBundle(ir_version=IR_VERSION, source=_descriptor(),
                         extractor_id="e", extractor_version="1",
                         config_fingerprint="f")
    b.facts.append(FactRecord(
        fact_id="fact_x", subject="s", predicate="p", value="v",
        value_type="str", evidence_chunk_id="missing"))
    with pytest.raises(InvalidIRError):
        b.validate()
