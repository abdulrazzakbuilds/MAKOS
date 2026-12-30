# ADR-007 - Context budget is an API-level contract

**Decision:** the caller supplies the MCTX budget, the response reports
exact-or-estimated accounting, the envelope, not just chunk bodies, is
counted. **Status: adopted, implemented, tested.**
