"""Deterministic identity for sources, revisions, units and chunks.

Implements the identity recipes from the format specification:

* ``source_id``           = UUIDv5(namespace, "source:" + workspace + ":" + logical_uri)
* ``source_revision_id``  = UUIDv5(namespace, "revision:" + source_id + ":" +
                             content_sha256 + ":" + extractor_id + ":" +
                             extractor_version + ":" + config_fingerprint)
* ``unit_id``             = UUIDv5(namespace, "unit:" + source_revision_id + ":" +
                             unit_kind + ":" + canonical_locator_json)
* ``chunk_id``            = UUIDv5(namespace, "chunk:" + source_revision_id + ":" +
                             extractor_id + ":" + extractor_version + ":" +
                             canonical_locator_json + ":" + content_sha256)
* ``generation_id``       = UUIDv5(namespace, "generation:" + artifact_id + ":" +
                             member set fingerprint)

Determinism gives us idempotent ingestion for free: compiling the same bytes
with the same extractor and configuration twice yields identical IDs, so the
second run is a no-op (verified by tests). UUIDv5 uses SHA-1 internally; it
is used for *identity*, not security. Content integrity always uses SHA-256.

The namespace UUID below is fixed. Do not change it: doing so changes every
identity ever issued and is a format-level breaking change.
"""

from __future__ import annotations

import uuid

from .hashing import canonical_json, sha256_hex_digest_of_parts

# Fixed MCTX v1 identity namespace (UUIDv5 namespace, arbitrary but frozen).
MCTX_V1_NAMESPACE = uuid.UUID("8f14e45f-ceea-4b6b-9a1b-2b0a6a5d3f11")

_PREFIXES = {
    "source": "src",
    "revision": "rev",
    "unit": "unit",
    "chunk": "chk",
    "generation": "gen",
    "derivation": "der",
    "symbol": "sym",
    "edge": "edge",
    "fact": "fact",
    "run": "run",
    "workspace": "ws",
    "artifact": "mctx",
    "context": "ctx",
    "blob": "blob",
}


def _v5(kind: str, key: str) -> str:
    raw = uuid.uuid5(MCTX_V1_NAMESPACE, f"{kind}:{key}").hex
    prefix = _PREFIXES[kind]
    return f"{prefix}_{raw}"


def workspace_id(name: str) -> str:
    """Deterministic workspace identity from its logical name."""
    return _v5("workspace", name)


def source_id(workspace_id_: str, logical_uri: str) -> str:
    """Stable identity of a logical source path/object within a workspace."""
    return _v5("source", f"{workspace_id_}\x00{logical_uri}")


def source_revision_id(
    source_id_: str,
    content_sha256: str,
    extractor_id: str,
    extractor_version: str,
    config_fingerprint: str,
) -> str:
    """Immutable identity of one observed version of a source.

    Follows the spec recipe:
    ``hash(source_id + content_hash + extractor identity + config fingerprint)``
    """
    return _v5(
        "revision",
        sha256_hex_digest_of_parts(
            source_id_, content_sha256, extractor_id, extractor_version, config_fingerprint
        ),
    )


def unit_id(source_revision_id_: str, unit_kind: str, locator: dict) -> str:
    """Identity of a semantic unit within one source revision."""
    return _v5(
        "unit",
        sha256_hex_digest_of_parts(
            source_revision_id_, unit_kind, canonical_json(locator)
        ),
    )


def chunk_id(
    source_revision_id_: str,
    extractor_id: str,
    extractor_version: str,
    locator: dict,
    content_sha256: str,
) -> str:
    """Identity of a retrievable evidence chunk within one revision.

    Follows the spec recipe:
    ``hash(revision + extractor + version + canonical_locator + content_hash)``
    """
    return _v5(
        "chunk",
        sha256_hex_digest_of_parts(
            source_revision_id_,
            extractor_id,
            extractor_version,
            canonical_json(locator),
            content_sha256,
        ),
    )


def generation_id(artifact_id: str, member_fingerprint: str, sequence: int) -> str:
    """Identity of an index generation.

    ``member_fingerprint`` is a hash over the sorted (source_id, revision_id)
    membership set; ``sequence`` guarantees uniqueness when membership is
    identical across rebuilds (e.g. re-extraction after a bug fix).
    """
    return _v5(
        "generation", f"{artifact_id}\x00{member_fingerprint}\x00{sequence}"
    )


def symbol_id(unit_id_: str, qualified_name: str) -> str:
    return _v5("symbol", sha256_hex_digest_of_parts(unit_id_, qualified_name))


def edge_id(from_node: str, to_node: str, edge_type: str) -> str:
    return _v5("edge", sha256_hex_digest_of_parts(from_node, to_node, edge_type))


def fact_id(subject: str, predicate: str, evidence_chunk_id: str) -> str:
    return _v5("fact", sha256_hex_digest_of_parts(subject, predicate, evidence_chunk_id))


def derivation_id(algorithm_id: str, input_hash_set_fingerprint: str) -> str:
    return _v5("derivation", sha256_hex_digest_of_parts(algorithm_id, input_hash_set_fingerprint))


def run_id(source_revision_id_: str, extractor_id: str, started_at: str) -> str:
    return _v5("run", sha256_hex_digest_of_parts(source_revision_id_, extractor_id, started_at))


def random_artifact_id() -> str:
    """Random (non-deterministic) artifact identity.

    Artifacts are unique objects, not content-derived values; two copies of
    the same workspace are legitimately distinct artifacts.
    """
    return f"mctx_{uuid.uuid4().hex}"


def random_context_id() -> str:
    return f"ctx_{uuid.uuid4().hex}"


def random_blob_id(sha256: str) -> str:
    return _v5("blob", sha256)
