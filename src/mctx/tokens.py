"""Token accounting: estimator + tokenizer adapter contract.

Implements FR-TOK-001..FR-TOK-005 from the PRD:

* tokenizer adapters are pluggable and identified by name/version;
* an unknown model NEVER silently gets "exact" counts - the fallback
  estimator is explicitly labeled ``estimated`` in every response;
* the full serialized envelope is counted, not just chunk bodies;
* a conservative safety margin is applied by the packer.

The default estimator is deliberately conservative (it biases high) so that
a bundle packed under budget by the estimator is unlikely to overflow a real
provider tokenizer. It is a heuristic: the response always says so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['\-][A-Za-z0-9]+)*")
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{11,}")
_CJK_RE = re.compile(r"[\u3000-\u9fff\uac00-\ud7af]")


@dataclass(frozen=True)
class TokenCount:
    """A token count together with the honesty label of how it was produced."""

    count: int
    method: str  # "exact_tokenizer" | "estimated"
    tokenizer_id: str  # e.g. "mctx/conservative-estimator-1", "openai/cl100k_base"

    def to_dict(self) -> dict:
        return {
            "count": self.count,
            "method": self.method,
            "tokenizer_id": self.tokenizer_id,
        }


class TokenizerAdapter:
    """Contract for token counting adapters (FR-TOK-001).

    Adapters MUST:

    * expose a stable ``adapter_id`` naming provider and tokenizer;
    * declare ``method``: ``"exact_tokenizer"`` only when ``count`` returns
      the provider's real token count, ``"estimated"`` otherwise;
    * never silently change method (invariant I-05: no hidden accounting).
    """

    adapter_id: str = "abstract"
    method: str = "estimated"

    def count(self, text: str) -> int:  # pragma: no cover - interface
        raise NotImplementedError

    def count_label(self, text: str) -> TokenCount:
        return TokenCount(self.count(text), self.method, self.adapter_id)


class ConservativeEstimator(TokenizerAdapter):
    """Default estimator used when no exact tokenizer is configured.

    Method (documented, deterministic, intentionally biased high):

    1. base = word count of latin-script text;
    2. add 1 token per 2 punctuation/symbol characters (operators, brackets);
    3. long identifiers (>=12 chars) count as 2 tokens (real BPE splits them);
    4. CJK code points count 1 token each (providers rarely merge them);
    5. whitespace runs between words add nothing (sub-word merge assumption).

    This tracks cl100k/o200k within roughly -10%..+45% on mixed prose and
    code in informal testing on this project's fixtures; the packer adds a
    safety margin on top (default 5%) because the estimate can run low on
    pathological inputs (e.g. minified code). It is an ESTIMATE and every
    response using it says so.
    """

    adapter_id = "mctx/conservative-estimator-1"
    method = "estimated"

    def count(self, text: str) -> int:
        if not text:
            return 0
        words = _WORD_RE.findall(text)
        total = len(words)
        # long identifiers split into multiple BPE tokens
        for w in words:
            if len(w) >= 12:
                total += 1
        letters = sum(len(w) for w in words)
        non_space = len(text) - sum(1 for c in text if c.isspace())
        punct = max(0, non_space - letters)
        total += (punct + 1) // 2
        total += len(_CJK_RE.findall(text))
        return max(total, (len(text) + 3) // 4)  # never below chars/4


class TiktokenAdapter(TokenizerAdapter):
    """Exact adapter for OpenAI tokenizers, used when ``tiktoken`` is installed."""

    method = "exact_tokenizer"

    def __init__(self, encoding_name: str = "cl100k_base") -> None:
        import tiktoken  # lazy import; optional extra

        self._enc = tiktoken.get_encoding(encoding_name)
        self.adapter_id = f"openai/{encoding_name}"

    def count(self, text: str) -> int:
        return len(self._enc.encode(text, disallowed_special=()))


class TokenAccountant:
    """Facade over exactly one active adapter; the response always reports
    which one was used (invariant I-05)."""

    def __init__(
        self,
        adapter: TokenizerAdapter | None = None,
        safety_margin_pct: float = 5.0,
    ) -> None:
        self.adapter = adapter or ConservativeEstimator()
        self.safety_margin_pct = safety_margin_pct

    @property
    def method(self) -> str:
        return self.adapter.method

    @property
    def tokenizer_id(self) -> str:
        return self.adapter.adapter_id

    def count(self, text: str) -> TokenCount:
        return self.adapter.count_label(text)

    def margin(self, budget: int) -> int:
        """Tokens reserved for provider formatting overhead (FR-TOK-003/004)."""
        return int(round(budget * self.safety_margin_pct / 100.0))
