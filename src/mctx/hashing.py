"""Deterministic hashing helpers.

All content hashes are SHA-256 over exact bytes. Canonical JSON is used when
hashing structured data so that the same logical value always produces the
same hash regardless of key ordering.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def sha256_bytes(data: bytes) -> str:
    """SHA-256 hex digest over exact bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """SHA-256 hex digest over the UTF-8 encoding of ``text``."""
    return sha256_bytes(text.encode("utf-8"))


def canonical_json(value: Any) -> str:
    """Serialize ``value`` deterministically (sorted keys, no whitespace)."""

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_canonical(value: Any) -> str:
    """SHA-256 over the canonical JSON serialization of ``value``."""
    return sha256_text(canonical_json(value))


def sha256_hex_digest_of_parts(*parts: str) -> str:
    """Hash a sequence of strings with a NUL separator.

    The NUL byte cannot appear inside normal text parts, so concatenation
    ambiguity ("ab" + "c" vs "a" + "bc") is impossible.
    """
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()
