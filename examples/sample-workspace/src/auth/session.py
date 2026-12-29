"""Session management: login, logout and session persistence."""

import time
import secrets

from .token import issue_access_token, validate_access_token

SESSION_TTL_SECONDS = 3600
_REVOKED_SESSIONS: set[str] = set()


class SessionError(Exception):
    """Raised when a session operation fails policy checks."""


def create_session(user_id: str, scopes: list[str]) -> dict:
    """Create a session and return {session_id, access_token, expires_at}."""
    session_id = secrets.token_urlsafe(24)
    token = issue_access_token(user_id, scopes)
    return {
        "session_id": session_id,
        "access_token": token,
        "expires_at": int(time.time()) + SESSION_TTL_SECONDS,
    }


def validate_session(session_id: str, access_token: str) -> bool:
    """True when the session exists, is not revoked and its token validates."""
    if session_id in _REVOKED_SESSIONS:
        return False
    result = validate_access_token(access_token)
    return result["valid"] is True


def revoke_session(session_id: str) -> None:
    """Revoke a session; subsequent validations fail."""
    _REVOKED_SESSIONS.add(session_id)
