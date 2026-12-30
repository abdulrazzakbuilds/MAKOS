# ADR-008 - MCP is an adapter, not core storage

**Decision:** the MCP server wraps the same retrieval APIs, artifact
semistics never depend on the protocol. **Status: adopted.** The v0.1
`serve` command implements the core JSON-RPC/stdio subset and is labeled
experimental until compliance-tested.
