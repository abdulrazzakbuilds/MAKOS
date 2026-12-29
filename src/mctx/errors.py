"""MCTX error contract.

Implements the stable error code contract from the system architecture
(API_SPEC section "Error contract"). Every error carries:

* a stable machine-readable ``code``;
* a safe human-readable ``message`` (no stack traces, no raw content);
* a ``retryable`` flag;
* optional sanitized ``details``.

Library code raises :class:`MCTXError` subclasses; the CLI and SDK translate
them to structured output. Codes are part of the public API and must not be
renamed between minor versions.
"""

from __future__ import annotations

from typing import Any


class MCTXError(Exception):
    """Base class for all MCTX errors."""

    code = "MCTX_ERROR"
    retryable = False

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            out["details"] = self.details
        return out


class InvalidArtifactError(MCTXError):
    """File is not a valid .mctx artifact (header, application id, schema)."""

    code = "MCTX_INVALID_ARTIFACT"


class UnsupportedFormatVersionError(MCTXError):
    """Artifact format major version is not supported by this reader."""

    code = "MCTX_UNSUPPORTED_FORMAT_VERSION"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details=details)


class SourceAccessDeniedError(MCTXError):
    """Caller is not authorized for the requested source/content."""

    code = "MCTX_SOURCE_ACCESS_DENIED"


class PolicyBlockedError(MCTXError):
    """A security or data-handling policy blocked the operation."""

    code = "MCTX_POLICY_BLOCKED"


class ExtractorError(MCTXError):
    """An extractor failed on a source."""

    code = "MCTX_EXTRACTOR_FAILED"


class ExtractorTimeoutError(ExtractorError):
    """Extractor exceeded its time budget."""

    code = "MCTX_EXTRACTOR_TIMEOUT"
    retryable = True


class TokenBudgetTooSmallError(MCTXError):
    """The requested token budget cannot fit even the mandatory envelope."""

    code = "MCTX_TOKEN_BUDGET_TOO_SMALL"


class InsufficientEvidenceError(MCTXError):
    """Raised only when a caller demands strict mode and evidence is lacking.

    Normal retrieval returns a bundle with ``status="insufficient"`` instead
    of raising; strict callers may opt into this exception.
    """

    code = "MCTX_INSUFFICIENT_EVIDENCE"


class GenerationNotReadyError(MCTXError):
    """No committed/active index generation is available to query."""

    code = "MCTX_GENERATION_NOT_READY"


class SourceChangedError(MCTXError):
    """Source bytes changed while an operation depended on them."""

    code = "MCTX_SOURCE_CHANGED"
    retryable = True


class InvalidIRError(MCTXError):
    """Extractor output violated the canonical IR contract."""

    code = "MCTX_INVALID_IR"


class InvalidProfileError(MCTXError):
    """Context profile failed validation."""

    code = "MCTX_INVALID_PROFILE"


class HandleInvalidError(MCTXError):
    """Expansion handle is malformed, expired, or bound to another context."""

    code = "MCTX_HANDLE_INVALID"


class LocatorError(MCTXError):
    """Locator object is invalid for its kind."""

    code = "MCTX_INVALID_LOCATOR"
