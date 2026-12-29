"""Requirement traceability and schema-consistency checks.

Maps the PRD's MVP release-gate items (section 8.1) and key invariants to
the tests that verify them, and checks that the shipped JSON Schemas stay
structurally in sync with actual engine output.

Run `pytest tests/test_traceability.py -v` to see each gate item pass.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# MVP release gate (PRD 8.1) -> verifying tests in this suite.
# This mapping is itself part of the release evidence.
MVP_GATE = {
    "1. compile Markdown/text, JSON/YAML, TS/JS and Python into .mctx":
        ["tests/test_extractors.py", "tests/test_compiler.py"],
    "2. no source file modified during compilation":
        ["tests/test_compiler.py::test_idempotent_recompile_no_new_generation"],
    "3. every indexed unit has revision, hash and locator":
        ["tests/test_retrieval.py::test_provenance_on_every_item"],
    "4. retrieval without an LLM or embedding model":
        ["tests/test_retrieval.py::test_exact_symbol_match_ranks_first",
         "tests/test_retrieval.py::test_lexical_phrase_retrieval"],
    "5. context bundles obey budget with labeled counting method":
        ["tests/test_retrieval.py::test_budget_never_exceeded",
         "tests/test_retrieval.py::test_token_method_is_declared",
         "tests/test_core.py::test_estimator_is_labeled_estimated"],
    "6. caller can expand into additional exact evidence":
        ["tests/test_retrieval.py::test_expansion_handle_roundtrip"],
    "7. source edit creates new revision without half-built index":
        ["tests/test_compiler.py::test_changed_file_creates_new_revision_and_generation",
         "tests/test_compiler.py::test_atomicity_failure_leaves_previous_generation",
         "tests/test_format.py::test_wal_artifact_reopens_after_unclean_close"],
    "8. mctx verify checks integrity, versions, hashes, references":
        ["tests/test_security_cli.py::test_cli_verify_fails_on_corruption",
         "tests/test_format.py"],
    "9. CLI and Python SDK operate on the same artifact":
        ["tests/test_security_cli.py::test_cli_full_workflow",
         "tests/test_retrieval.py"],
    "10. benchmark compares against full-source and chunk baselines":
        ["benchmark/run_benchmark.py", "benchmark/reports/REPORT.md"],
}


@pytest.mark.parametrize("gate_item", sorted(MVP_GATE), ids=lambda g: g[:40])
def test_mvp_gate_has_verifying_artifacts(gate_item):
    for ref in MVP_GATE[gate_item]:
        file_part = ref.rsplit("::", 1)[0]
        path = REPO / file_part
        assert path.exists(), \
            f"missing verification artifact for: {gate_item} -> {ref}"
        if "::" in ref:
            test_name = ref.rsplit("::", 1)[1]
            assert test_name in path.read_text(), \
                f"{gate_item}: {test_name} not found in {file_part}"


def test_bundle_output_matches_shipped_schema_shape(compiled):
    """Structural check: every key the shipped context-bundle schema marks
    required is present in actual engine output. (Full JSON Schema
    validation is available to external tooling; this keeps the shipped
    schema honest without adding a jsonschema dependency.)"""
    schema = json.loads(
        (REPO / "schemas" / "context-bundle.schema.json").read_text())
    result = compiled.retrieve("token validation", token_budget=2500)
    data = result.to_dict()
    for key in schema["required"]:
        assert key in data, f"bundle output missing required key {key!r}"
    ta_schema = schema["properties"]["token_accounting"]
    for key in ta_schema["required"]:
        assert key in data["token_accounting"]
    item_required = schema["properties"]["items"]["items"]["required"]
    assert data["items"], "expected at least one item"
    for item in data["items"]:
        for key in item_required:
            assert key in item, f"item missing required key {key!r}"
    # status values stay within the schema enum
    assert data["status"] in schema["properties"]["status"]["enum"]
    # items never leak a forbidden extra: every item carries provenance
    for item in data["items"]:
        assert item["content_sha256"] and item["locator"]


def test_locator_schema_kinds_match_implementation():
    from mctx.locator import _KINDS
    schema = json.loads(
        (REPO / "schemas" / "locator.schema.json").read_text())
    schema_kinds = {
        branch["properties"]["kind"]["const"]
        for branch in schema["oneOf"]
    }
    assert schema_kinds == set(_KINDS), \
        "shipped locator schema out of sync with mctx/locator.py"


def test_prd_priorities_are_represented():
    """The invariants that must become code-level assertions (architecture
    section 10) each have at least one enforcing test."""
    invariants = {
        "I-02 traceability": "tests/test_retrieval.py::test_provenance_on_every_item",
        "I-03 permission before content": "tests/test_retrieval.py::test_restricted_sources_never_leak",
        "I-05 no hidden token accounting": "tests/test_core.py::test_estimator_is_labeled_estimated",
        "I-06 may say insufficient": "tests/test_retrieval.py::test_insufficient_when_no_evidence",
        "I-07 atomic generations": "tests/test_compiler.py::test_atomicity_failure_leaves_previous_generation",
        "I-12 budget includes envelope": "tests/test_retrieval.py::test_budget_includes_envelope_not_just_bodies",
    }
    for name, ref in invariants.items():
        path = REPO / ref.rsplit("::", 1)[0]
        assert path.exists(), f"missing enforcing test for {name}"
        if "::" in ref:
            test_name = ref.rsplit("::", 1)[1]
            assert test_name in path.read_text(), \
                f"{name}: {test_name} not found in {path.name}"
