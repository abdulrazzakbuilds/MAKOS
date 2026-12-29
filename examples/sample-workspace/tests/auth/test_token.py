"""Tests for the token validation contract."""

from src.auth.token import issue_access_token, validate_access_token


def test_valid_token_roundtrip():
    token = issue_access_token("u_1001", ["profile"])
    result = validate_access_token(token)
    assert result["valid"] is True
    assert result["claims"]["sub"] == "u_1001"


def test_tampered_token_rejected():
    token = issue_access_token("u_1001", ["profile"])
    result = validate_access_token(token[:-2] + "xx")
    assert result["valid"] is False
    assert result["reason"] in ("bad_signature", "malformed")


def test_malformed_token_rejected():
    assert validate_access_token("not-a-jwt")["reason"] == "malformed"
