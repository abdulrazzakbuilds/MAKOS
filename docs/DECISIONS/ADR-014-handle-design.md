# ADR-014 — Expansion handles are HMAC-signed integrity tokens

**Decision:** handles bind {context, artifact, generation, query
fingerprint, visibility set, expiry} with HMAC-SHA256 over an
artifact-local secret; expansion re-applies current visibility policy.
**Status: implemented, tamper-tested.**

Handles are tamper-evidence and binding, not authorization (the secret
lives in the artifact a local reader already holds). Server deployments
should mint with a server-side key — documented extension point.
