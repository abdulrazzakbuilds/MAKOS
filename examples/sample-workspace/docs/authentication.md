---
title: Authentication Architecture
owner: platform-team
status: approved
---

# Authentication

Acme API uses bearer access tokens issued by the auth service. All protected
routes require a valid token. Tokens are JSON Web Tokens signed with a
rotating HMAC key.

## Token validation

The `validateAccessToken` function in `src/auth/token.ts` performs three
checks in order:

1. structural parse of the three JWT segments (malformed otherwise);
2. HMAC-SHA256 signature verification against the current key version
   (`bad_signature` on mismatch);
3. issuer and expiry claim checks (`bad_issuer`, `expired`).

Validation never throws for invalid tokens; it returns a structured
`ValidationResult`. Signature comparison uses `timingSafeEqual` to avoid
timing oracles.

## Key rotation

Signing keys rotate every 30 days (`KEY_ROTATION_DAYS` in
`src/config/constants.ts`). During rotation both the current and previous
key version validate; after the overlap window only the new key remains.

## Refresh flow

Clients call `refreshAccessToken` with a refresh token. Refresh tokens are
single-use, expire after 14 days, and revocation is immediate. When a
refresh token is expired or revoked the call throws; clients must
re-authenticate.

## Session policy

The Python session layer (`src/auth/session.py`) binds sessions to tokens.
Sessions are revoked server-side with `revoke_session`; a revoked session
fails validation even if its access token is still unexpired. Session TTL
is 3600 seconds by default.

## Error codes

| Code | HTTP | Meaning |
|---|---|---|
| missing_bearer_token | 401 | No Authorization header |
| bad_signature | 401 | Token not signed by current key |
| bad_issuer | 401 | Token issued by another party |
| expired | 401 | Token expiry passed |
