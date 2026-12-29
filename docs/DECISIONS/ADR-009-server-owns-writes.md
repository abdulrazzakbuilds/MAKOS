# ADR-009 — Server deployments own artifact writes

**Decision:** clients never concurrently mutate SQLite artifacts over a
network share. **Status: adopted as a constraint** (v0.1 is local-first;
no server component yet).
