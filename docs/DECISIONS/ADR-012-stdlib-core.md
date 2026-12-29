# ADR-012 — Zero-dependency core

**Decision:** the engine requires only the Python 3.11+ standard library;
PyYAML and tiktoken are optional extras.
**Status: implemented.**

Rationale: maximally portable embedding in other systems (the "other
developers can use this" requirement), minimal supply chain, deterministic
offline operation. Consequences: YAML sources degrade visibly without
PyYAML; token counts default to the clearly-labeled conservative estimator.
