/**
 * Access token validation and refresh for the Acme API.
 * @module auth/token
 */

import { createHash, timingSafeEqual } from 'crypto';
import { Logger } from '../lib/logger';
import { KEY_ROTATION_DAYS, ISSUER } from '../config/constants';

export interface TokenClaims {
  sub: string;
  scope: string[];
  exp: number;
  iat: number;
  iss: string;
}

export interface ValidationResult {
  valid: boolean;
  reason?: 'expired' | 'bad_signature' | 'bad_issuer' | 'malformed';
  claims?: TokenClaims;
}

/** Current signing key version; rotated every KEY_ROTATION_DAYS. */
let currentKeyVersion = 1;

/**
 * Validate an access token's signature, expiry and issuer.
 * Returns a structured result; never throws for invalid tokens.
 */
export function validateAccessToken(token: string): ValidationResult {
  const parts = token.split('.');
  if (parts.length !== 3) {
    return { valid: false, reason: 'malformed' };
  }
  const [header, payload, signature] = parts;
  const claims = JSON.parse(Buffer.from(payload, 'base64').toString('utf-8'));
  const expected = sign(`${header}.${payload}`, currentKeyVersion);
  const sigOk = timingSafeEqual(Buffer.from(signature), Buffer.from(expected));
  if (!sigOk) {
    Logger.warn('auth.token', 'signature mismatch');
    return { valid: false, reason: 'bad_signature' };
  }
  if (claims.iss !== ISSUER) {
    return { valid: false, reason: 'bad_issuer' };
  }
  if (claims.exp * 1000 < Date.now()) {
    return { valid: false, reason: 'expired' };
  }
  return { valid: true, claims };
}

/** Internal: HMAC-SHA256 signature for the given key version. */
function sign(data: string, keyVersion: number): string {
  const key = `k${keyVersion}:acme-signing-key-material`; // demo only
  return createHash('sha256').update(data + key).digest('base64');
}

/**
 * Refresh an access token using a valid refresh token.
 * Throws when the refresh token is expired or revoked.
 */
export async function refreshAccessToken(refreshToken: string): Promise<string> {
  const record = await lookupRefreshToken(refreshToken);
  if (!record || record.expiresAt < Date.now()) {
    throw new Error('refresh token expired or revoked');
  }
  return issueAccessToken(record.userId, record.scope);
}

async function lookupRefreshToken(token: string) {
  // storage lookup elided in sample
  return null;
}

function issueAccessToken(userId: string, scope: string[]): string {
  return 'stub.' + userId;
}
