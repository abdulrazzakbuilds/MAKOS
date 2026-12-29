"""Python SDK - the primary developer interface (FR-INT-002).

    from mctx import MCTXClient

    client = MCTXClient("workspace.mctx")
    artifact = client.create_workspace("my-workspace")   # once
    report = client.compile(["./repo", "./docs"])        # ingest + index
    result = client.retrieve("How is auth enforced?",
                             token_budget=4000, task_type="coding")
    print(result.render())

The same artifact is fully operable from the CLI - both use this layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifact import Artifact
from .compiler import CompileReport, Compiler
from .errors import MCTXError
from .extractors.base import ExtractOptions
from .profiles import ContextProfile, profile_to_options
from .retrieval.engine import ContextBundle, RetrievalEngine, RetrievalOptions
from .security import SecurityPolicy
from .tokens import TokenAccountant, TiktokenAdapter
from .verify import verify_artifact


class MCTXClient:
    """Entry point. ``local_path`` is a .mctx SQLite artifact file."""

    def __init__(self, local_path: str | Path, *,
                 exact_tokenizer: bool = False):
        self.path = Path(local_path)
        self._artifact: Artifact | None = None
        self._engine: RetrievalEngine | None = None
        accountant = None
        if exact_tokenizer:
            try:
                accountant = TokenAccountant(TiktokenAdapter())
            except Exception:
                accountant = TokenAccountant()
        self.accountant = accountant or TokenAccountant()

    # -- lifecycle ------------------------------------------------------------

    def create_workspace(self, name: str) -> Artifact:
        """Create a new artifact (fails if the file exists)."""
        if self._artifact:
            self._artifact.close()
        self._artifact = Artifact.create(self.path, name)
        return self._artifact

    def open(self, *, readonly: bool | None = None) -> Artifact:
        """Open an existing artifact with the spec reader algorithm."""
        if self._artifact is not None and self._artifact.closed:
            self._artifact = None  # reopen after explicit close
        if self._artifact is None:
            self._artifact = Artifact.open(self.path, readonly=readonly)
        return self._artifact

    def close(self) -> None:
        if self._artifact:
            self._artifact.close()
            self._artifact = None

    def __enter__(self) -> "MCTXClient":
        self.open()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- ingestion --------------------------------------------------------------

    def add_roots(self, roots: list[str | Path]) -> list[str]:
        """Register source roots persistently in the artifact (blueprint
        CLI ``add``). Returns the stored root list. Later compile/refresh
        calls use the stored roots when none are passed."""
        art = self.open()
        stored = list(art.meta_get("source_roots") or [])
        for root in roots:
            resolved = str(Path(root).resolve())
            if resolved not in stored:
                stored.append(resolved)
        art.meta_set("source_roots", stored)
        return stored

    def roots(self) -> list[str]:
        return list(self.open(readonly=True).meta_get("source_roots") or [])

    def compile(
        self,
        roots: list[str | Path] | None = None,
        *,
        policy: SecurityPolicy | None = None,
        extra_ignore: list[str] | None = None,
        options: ExtractOptions | None = None,
    ) -> CompileReport:
        art = self.open()
        if roots is None:
            roots = [Path(r) for r in (art.meta_get("source_roots") or [])]
            if not roots:
                raise MCTXError(
                    "no source roots given and none stored; pass roots or"
                    " call add_roots()/`mctx add` first")
        return Compiler(art).compile(roots, policy=policy,
                                     extra_ignore=extra_ignore,
                                     options=options)

    def refresh(self, roots: list[str | Path] | None = None,
                **kwargs: Any) -> CompileReport:
        """Incremental refresh: same call; unchanged sources are skipped and
        only changed content creates new revisions/generations."""
        return self.compile(roots, **kwargs)

    # -- retrieval ---------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        *,
        task_type: str = "general",
        token_budget: int = 6000,
        detail_level: str = "evidence",
        max_graph_hops: int = 1,
        visibilities: tuple[str, ...] | list[str] | None = None,
        profile: ContextProfile | None = None,
        options: RetrievalOptions | None = None,
    ) -> ContextBundle:
        art = self.open(readonly=True)
        if self._engine is None:
            self._engine = RetrievalEngine(art, self.accountant)
        if options is None:
            if profile is not None:
                options = profile_to_options(profile, token_budget)
                options.task_type = task_type if task_type != "general" \
                    else options.task_type
                if max_graph_hops != 1:
                    options.max_graph_hops = max_graph_hops
            else:
                options = RetrievalOptions(
                    task_type=task_type,
                    token_budget=token_budget,
                    detail_level=detail_level,
                    max_graph_hops=max_graph_hops,
                )
        if visibilities is not None:
            options.visibilities = tuple(visibilities)
        return self._engine.retrieve(query, options)

    def expand(self, handle: str, additional_budget: int = 2000,
               **kwargs: Any) -> ContextBundle:
        if self._engine is None:
            art = self.open(readonly=True)
            self._engine = RetrievalEngine(art, self.accountant)
        return self._engine.expand(handle, additional_budget, **kwargs)

    # -- inspection ----------------------------------------------------------------

    def inspect(self) -> dict[str, Any]:
        return self.open(readonly=True).meta()

    def stats(self) -> dict[str, Any]:
        return self.open(readonly=True).stats()

    def verify(self, deep: bool = False) -> dict[str, Any]:
        return verify_artifact(self.path, deep=deep)
