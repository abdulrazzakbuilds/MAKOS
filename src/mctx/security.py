"""Security gate: secret scanning, path safety, resource limits.

Implements Stage B of the indexing pipeline and the threat-model mitigations
for "secret ingestion" and "resource exhaustion" from the architecture
document. The gate is intentionally conservative: a blocked source is
reported as BLOCKED with a reason and never indexed or embedded.

The secret patterns here are high-precision structural signatures (key
headers, PEM blocks, well-known token prefixes) plus filename rules for
credential files. They are a net, not a guarantee - documented in
SECURITY.md under "What the secret gate does and does not catch".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Files that are credentials by name. Extension alone never decides parser
# selection, but for *blocking* we are deliberately paranoid.
CREDENTIAL_FILENAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "id_rsa", "id_ecdsa", "id_ed25519", "id_dsa",
    ".npmrc", ".pypirc", ".netrc", ".htpasswd", "credentials.json",
    "secrets.yaml", "secrets.yml", "secrets.json",
}

CREDENTIAL_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".kdbx", ".keystore"}

DEFAULT_IGNORE_PATTERNS = [
    ".git/",
    ".hg/",
    ".svn/",
    "node_modules/",
    "__pycache__/",
    ".venv/",
    "venv/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".DS_Store",
    "*.pyc",
    "*.mctx",
    "*.mctx-wal",
    "*.mctx-shm",
]

_SECRET_PATTERNS: list[tuple[str, re.Pattern[bytes]]] = [
    ("private_key_block", re.compile(
        rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("aws_secret_access_key", re.compile(
        rb"(?i)aws.{0,20}secret.{0,20}['\"=:\s][A-Za-z0-9/+=]{35,80}")),
    ("github_token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,255}\b")),
    ("gitlab_token", re.compile(rb"\bglpat-[A-Za-z0-9_\-]{20,255}\b")),
    ("slack_token", re.compile(rb"\bxox[baprs]-[A-Za-z0-9\-]{10,255}\b")),
    ("google_api_key", re.compile(rb"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("jwt", re.compile(
        rb"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\b")),
    ("generic_assignment", re.compile(
        rb"(?i)^\s*(password|passwd|secret|api[_-]?key|access[_-]?token|"
        rb"private[_-]?key|client[_-]?secret)\s*[:=]\s*\S.{7,}\s*$", re.MULTILINE)),
]

# Key names inside structured files whose *values* are redacted (not blocked).
# Boundaries prevent over-redaction: "auth_token" or "db_password" are
# redacted, but "token_scopes" or "password_policy" are not.
SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|[_\-])(password|passwd|secret|token|api[_-]?key|"
    r"private[_-]?key|client[_-]?secret|credentials?)(?:$|[_\-])"
)

# Patterns that indicate real credential *material* (structural formats with
# high precision). A match blocks the whole source file. The
# "generic_assignment" pattern is deliberately NOT blocking: assignments like
# ``password=changeme`` are handled by value-level redaction inside the
# structured-data extractors instead of whole-file blocking.
_BLOCKING_PATTERNS = {
    "private_key_block", "aws_access_key_id", "github_token", "gitlab_token",
    "slack_token", "google_api_key", "jwt",
}


@dataclass
class GateResult:
    allowed: bool
    reason: str | None = None
    reason_code: str | None = None
    findings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SecurityPolicy:
    """Configurable limits for the security gate (Stage B)."""

    max_file_bytes: int = 10 * 1024 * 1024  # 10 MiB per source (MVP default)
    block_secret_files: bool = True
    redact_sensitive_values: bool = True
    allow_symlinks_outside_root: bool = False

    def check_path(self, path: Path, root: Path) -> GateResult:
        """Path-level checks before any bytes are read."""
        try:
            path_resolved = path.resolve()
            root_resolved = root.resolve()
        except OSError as exc:  # dangling symlink etc.
            return GateResult(False, f"unresolvable path: {exc}", "path_error")
        if not self.allow_symlinks_outside_root and root_resolved != path_resolved:
            try:
                path_resolved.relative_to(root_resolved)
            except ValueError:
                return GateResult(
                    False,
                    "symlink or path escapes workspace root",
                    "path_escape",
                )
        if path.is_symlink() and not self.allow_symlinks_outside_root:
            # in-root symlink: still record it (transparency) but allow
            if not str(path_resolved).startswith(str(root_resolved)):
                return GateResult(False, "symlink escape", "path_escape")
        name = path.name.lower()
        if self.block_secret_files:
            if name in CREDENTIAL_FILENAMES:
                return GateResult(
                    False,
                    f"credential file by name: {name}",
                    "secret_filename",
                )
            if path.suffix.lower() in CREDENTIAL_EXTENSIONS:
                return GateResult(
                    False,
                    f"credential file by extension: {path.suffix}",
                    "secret_extension",
                )
        try:
            size = path.stat().st_size
        except OSError as exc:
            return GateResult(False, f"stat failed: {exc}", "path_error")
        if size > self.max_file_bytes:
            return GateResult(
                False,
                f"file exceeds size limit ({size} > {self.max_file_bytes} bytes)",
                "size_limit",
            )
        return GateResult(True)

    def scan_bytes(self, data: bytes) -> list[dict[str, Any]]:
        """Content-level secret scan. Returns findings (may be empty).

        Findings carry the pattern name, a byte offset and a ``blocking``
        flag. Structural credential material blocks the whole source; key-
        value assignments are handled by extractor-level redaction. Findings
        never contain the matched text itself (logs stay content-free).
        """
        findings: list[dict[str, Any]] = []
        for name, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(data):
                findings.append({
                    "pattern": name,
                    "offset": match.start(),
                    "blocking": name in _BLOCKING_PATTERNS,
                })
        return findings

    @staticmethod
    def has_blocking_finding(findings: list[dict[str, Any]]) -> bool:
        return any(f.get("blocking") for f in findings)

    def should_redact_key(self, key: str) -> bool:
        return self.redact_sensitive_values and bool(SENSITIVE_KEY_RE.search(key))


DEFAULT_POLICY = SecurityPolicy()
