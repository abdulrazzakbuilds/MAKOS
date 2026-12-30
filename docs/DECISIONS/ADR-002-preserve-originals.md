# ADR-002 - Original sources are preserved separately from derived context

**Decision:** no destructive summarization, derived views never replace
original evidence. **Status: adopted, implemented** (chunks store exact
text, summaries table exists but v0.1 generates none).

Consequences: artifacts are larger than lossy summaries would be, retrieval
chooses what to send instead of pretending source information no longer
exists.
