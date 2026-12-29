/** Express middleware that enforces a valid access token on protected routes. */
import { Request, Response, NextFunction } from 'express';
import { validateAccessToken } from '../auth/token';

export function requireAuth(req: Request, res: Response, next: NextFunction) {
  const header = req.headers.authorization || '';
  const token = header.startsWith('Bearer ') ? header.slice(7) : null;
  if (!token) {
    return res.status(401).json({ error: 'missing_bearer_token' });
  }
  const result = validateAccessToken(token);
  if (!result.valid) {
    return res.status(401).json({ error: result.reason });
  }
  res.locals.claims = result.claims;
  next();
}
