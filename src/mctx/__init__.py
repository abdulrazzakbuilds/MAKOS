"""MCTX - source-traceable context compilation and retrieval for AI systems.

Public API:

    from mctx import MCTXClient

    client  = MCTXClient("workspace.mctx")
    artifact = client.compile("./project")            # ingest -> .mctx
    result  = artifact.retrieve("How does login work?",
                                token_budget=4000)    # budgeted evidence
    print(result.render())                            # model-ready envelope

See README.md for the full tour and docs/ for the specifications.
"""

from __future__ import annotations

__version__ = "0.1.0"

# format constants (re-exported for convenience)
from .schema import APPLICATION_ID, FORMAT_VERSION, FORMAT_NAME  # noqa: F401
from .errors import MCTXError  # noqa: F401


def __getattr__(name: str):  # lazy heavy imports
    if name == "MCTXClient":
        from .sdk import MCTXClient
        return MCTXClient
    if name == "Artifact":
        from .artifact import Artifact
        return Artifact
    if name == "Compiler":
        from .compiler import Compiler
        return Compiler
    raise AttributeError(f"module 'mctx' has no attribute {name!r}")


__all__ = [
    "MCTXClient", "Artifact", "Compiler", "MCTXError",
    "APPLICATION_ID", "FORMAT_VERSION", "FORMAT_NAME", "__version__",
]
