# ADR-005 - Immutable source revisions and atomic index generations

**Decision:** each source version is immutable, queries pin an index
generation, generations activate in a single transaction.
**Status: adopted, implemented, failure-injection tested.**
