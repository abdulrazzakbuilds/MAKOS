"""Access-token issue/validate for the Python services."""

import base64
import hashlib
import hmac
import json
import time

ISSUER = "acme-api"
KEY_VERSION = 1
ACCESS_TTL_SECONDS = 900


def issue_access_token(user_id: str, scopes: list[str]) -> str:
    """Issue a signed access token (HS256, demo key derivation)."""
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode()
    now = int(time.time())
    claims = {
        "sub": user_id,
        "scope": scopes,
        "iat": now,
        "exp": now + ACCESS_TTL_SECONDS,
        "iss": ISSUER,
    }
    payload = base64.urlsafe_b64encode(
        json.dumps(claims).encode()).decode().rstrip("=")
    sig = _sign(f"{header}.{payload}")
    return f"{header}.{payload}.{sig}"


def validate_access_token(token: str) -> dict:
    """Validate signature, expiry and issuer. Returns a structured result."""
    parts = token.split(".")
    if len(parts) != 3:
        return {"valid": False, "reason": "malformed"}
    header, payload, signature = parts
    expected = _sign(f"{header}.{payload}")
    if not hmac.compare_digest(signature, expected):
        return {"valid": False, "reason": "bad_signature"}
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    if claims.get("iss") != ISSUER:
        return {"valid": False, "reason": "bad_issuer"}
    if claims.get("exp", 0) < time.time():
        return {"valid": False, "reason": "expired"}
    return {"valid": True, "claims": claims}


def _sign(data: str) -> str:
    key = f"k{KEY_VERSION}:acme-signing-key-material"  # demo only
    digest = hmac.new(key.encode(), data.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")
