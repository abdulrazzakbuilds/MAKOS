"""Query normalization (retrieval stage 3, FR-RET-001).

Turns a natural-language or structured query into a normalized query object:
terms, quoted phrases, identifiers, paths and a task type. Deterministic and
language-agnostic; no model calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_WORD_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_\-.]*")
_CAMEL_RE = re.compile(r"[a-z0-9][A-Z]")
_PATHISH_RE = re.compile(r"(?:[\w\-]+/)+[\w\-.]+")
_QUOTED_RE = re.compile(r'"([^"]+)"')

# Small deterministic English stopword list. Removal is a documented ranking
# decision: OR-queries full of function words bury the discriminative terms
# in BM25. Identifiers and paths are never stopword-filtered.
STOPWORDS = frozenset("""
a an the is are was were what which who whom how does do did and or not in
on at to for of with by from as it its this that these those be been being
have has had when where why can could should would will shall may might
must i you we they he she them us me my your our their about into over
under between during before after up down out off again further then once
here there all any both each few more most other some such no nor only
own same so than too very just now
""".split())

TASK_TYPES = ("general", "qa", "coding", "debugging", "review", "sql",
              "configuration", "data")
DETAIL_LEVELS = ("map", "structure", "evidence")


@dataclass
class NormalizedQuery:
    raw: str
    terms: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    identifiers: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    task_type: str = "general"
    detail_level: str = "evidence"

    @property
    def fts_query(self) -> str:
        """FTS5 MATCH expression: phrases ANDed-in as phrases, terms ORed.

        Built defensively - every term is phrase-quoted so FTS5 syntax
        characters in user input can never inject MATCH operators.
        """
        parts: list[str] = []
        for phrase in self.phrases[:4]:
            parts.append('"' + phrase.replace('"', " ") + '"')
        for term in self.terms[:24]:
            parts.append('"' + term.replace('"', " ") + '"')
        return " OR ".join(parts) if parts else '""'


def normalize_query(
    query: str,
    task_type: str = "general",
    detail_level: str = "evidence",
) -> NormalizedQuery:
    query = (query or "").strip()
    nq = NormalizedQuery(raw=query, task_type=task_type, detail_level=detail_level)
    if task_type not in TASK_TYPES:
        nq.task_type = "general"
    if detail_level not in DETAIL_LEVELS:
        nq.detail_level = "evidence"

    phrases = _QUOTED_RE.findall(query)
    nq.phrases = [p.strip() for p in phrases if p.strip()][:8]

    # paths first (remove from consideration as terms later)
    for m in _PATHISH_RE.finditer(query):
        nq.paths.append(m.group(0))

    words = _WORD_RE.findall(query)
    seen: set[str] = set()
    for w in words:
        wl = w.lower()
        if wl in seen:
            continue
        seen.add(wl)
        is_identifier = bool(_CAMEL_RE.search(w) or "_" in w or "/" in w)
        if wl in STOPWORDS and not is_identifier:
            continue  # function words never enter the lexical query
        nq.terms.append(wl.rstrip(".").lstrip("."))
        # camelCase / snake_case identifiers are exact-match candidates
        if is_identifier:
            nq.identifiers.append(w)
        if "/" in w:
            nq.paths.append(w)

    # quoted phrases also become identifier candidates when single-word
    for phrase in nq.phrases:
        if " " not in phrase and _WORD_RE.fullmatch(phrase):
            nq.identifiers.append(phrase)

    # dedupe, keep order
    nq.terms = _dedupe(nq.terms)
    nq.identifiers = _dedupe(nq.identifiers)
    nq.paths = _dedupe(nq.paths)
    return nq


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for item in items:
        key = item.lower()
        if key not in seen and item:
            seen.add(key)
            out.append(item)
    return out
