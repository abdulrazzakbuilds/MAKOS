"""Candidate merge and ranking (architecture 17.4).

Transparent, testable pipeline:

1. exact identity matches get a strong deterministic priority;
2. each channel's ranked list is merged with Reciprocal Rank Fusion
   (RRF, k=60 - the documented rank constant);
3. bounded task-specific boosts are applied (symbol type, source class,
   graph proximity);
4. overlapping duplicates are collapsed (same unit or same source range)
   while complementary evidence is preserved.

Weights live in :class:`RankingConfig` - explicit, overridable from profiles,
and tuned against the benchmark (no claim of universal optimality, per the
architecture's ranking warning).
"""

from __future__ import annotations

from dataclasses import dataclass

from .channels import Candidate

RRF_K = 60  # standard reciprocal-rank-fusion constant


def _term_variants(term: str) -> tuple[str, ...]:
    """Deterministic light stemming for coverage matching: plural, simple
    past (-ed) and gerund (-ing) forms. Found necessary on the reference
    benchmark, where exact-substring matching missed 'tokens' vs 'token'
    and 'revoked' vs 'revoke' - dropping true evidence from bundles."""
    variants = [term]
    if term.endswith("ies") and len(term) > 4:
        variants.append(term[:-3] + "y")
    if term.endswith("es") and len(term) > 4:
        variants.append(term[:-2])
    if term.endswith("s") and len(term) > 3:
        variants.append(term[:-1])
    if term.endswith("ed") and len(term) > 4:
        variants.append(term[:-2])
        variants.append(term[:-1])
    if term.endswith("ing") and len(term) > 5:
        variants.append(term[:-3])
    return tuple(dict.fromkeys(v for v in variants if v))


def term_in(term: str, text: str) -> bool:
    """Does this query term match text? Variant substring, or a shared
    6+ character prefix (covers morphological families like
    validation/validate without expensive stemming)."""
    if any(v in text for v in _term_variants(term)):
        return True
    return len(term) >= 6 and term[:6] in text


@dataclass
class RankingConfig:
    exact_base: float = 100.0
    rrf_weight: float = 30.0
    term_coverage_weight: float = 8.0
    boost_symbol: float = 3.0
    boost_docs_for_qa: float = 2.0
    boost_code_for_coding: float = 3.0
    boost_data_for_sql: float = 3.0
    boost_signature_over_body: float = 1.5
    boost_outline: float = 1.0
    hop_penalty: float = 8.0
    graph_boost: float = 4.0
    low_relevance_floor: float = 0.35  # fraction of top score kept for packing


TASK_KIND_AFFINITY = {
    "coding": {"code": 1.0, "documentation": 0.4, "config": 0.3, "data": 0.2,
               "text": 0.2, "other": 0.2},
    "debugging": {"code": 1.0, "documentation": 0.3, "config": 0.3, "data": 0.2,
                  "text": 0.2, "other": 0.2},
    "review": {"code": 1.0, "documentation": 0.3, "config": 0.3, "data": 0.2,
               "text": 0.2, "other": 0.2},
    "qa": {"documentation": 1.0, "code": 0.5, "config": 0.4, "data": 0.3,
           "text": 0.5, "other": 0.3},
    "sql": {"data": 1.0, "code": 0.3, "documentation": 0.4, "config": 0.4,
            "text": 0.3, "other": 0.3},
    "configuration": {"config": 1.0, "documentation": 0.5, "code": 0.4,
                      "data": 0.4, "text": 0.3, "other": 0.3},
    "data": {"data": 1.0, "code": 0.3, "documentation": 0.4, "config": 0.5,
             "text": 0.4, "other": 0.3},
    "general": {"code": 0.6, "documentation": 0.8, "config": 0.5, "data": 0.5,
                "text": 0.6, "other": 0.5},
}


def fuse_and_rank(
    channels: dict[str, list[Candidate]],
    task_type: str,
    config: RankingConfig | None = None,
    terms: list[str] | None = None,
) -> list[Candidate]:
    """RRF-merge channel lists, apply term-coverage and task boosts, sort.

    ``terms`` are the stopword-filtered query terms; term coverage (the
    fraction of discriminative terms present in a candidate's text) is a
    direct relevance signal that rank-only RRF cannot see.
    """
    config = config or RankingConfig()
    terms = [t.lower() for t in (terms or [])]
    by_chunk: dict[str, Candidate] = {}
    rrf_scores: dict[str, float] = {}

    for channel_name, candidates in channels.items():
        for rank, cand in enumerate(candidates):
            if cand.chunk_id not in by_chunk:
                by_chunk[cand.chunk_id] = cand
            rrf_scores[cand.chunk_id] = rrf_scores.get(cand.chunk_id, 0.0) + \
                1.0 / (RRF_K + rank + 1)
            if channel_name == "exact":
                by_chunk[cand.chunk_id].signals["exact"] = 1.0

    affinity = TASK_KIND_AFFINITY.get(task_type, TASK_KIND_AFFINITY["general"])
    for chunk_id, cand in by_chunk.items():
        score = 0.0
        if cand.signals.get("exact"):
            score += config.exact_base
        score += config.rrf_weight * rrf_scores.get(chunk_id, 0.0)
        # term coverage: how many discriminative query terms this candidate
        # matches in its text, title, or SOURCE PATH (a query about
        # "configuration" should match files under config/ even when their
        # content uses different vocabulary - found on the reference
        # benchmark, where app.yaml was dropped for lacking the word
        # "token" while holding access_ttl_seconds).
        if terms:
            text_l = cand.text.lower()
            title_l = (cand.title or "").lower()
            path_l = (cand.path or "").lower()
            matched = sum(1 for t in terms
                          if term_in(t, text_l) or term_in(t, title_l)
                          or term_in(t, path_l))
            coverage = matched / len(terms)
            cand.signals["term_coverage"] = round(coverage, 3)
            score += config.term_coverage_weight * coverage
        # task/source-class affinity
        score *= 1.0 + 0.5 * (affinity.get(cand.source_kind, 0.3) - 0.5)
        # symbol shape bonuses
        if cand.chunk_kind == "symbol_signature":
            score += config.boost_signature_over_body
        if cand.chunk_kind == "file_outline":
            score += config.boost_outline
        if cand.unit_kind in ("function", "class", "method"):
            score += config.boost_symbol * 0.5
        # graph expansion: small boost + hop penalty (further = weaker)
        if cand.hop > 0:
            score += config.graph_boost - config.hop_penalty * (cand.hop - 1)
        cand.score = score

    # Tie-break on content position (path, line, kind) BEFORE chunk_id:
    # chunk ids embed workspace identity (uuidv5 of the workspace name), so
    # id-first tie-breaking would make equal-score selection depend on the
    # workspace name. Content-first ties make retrieval depend only on
    # artifact content, not workspace identity.
    ranked = sorted(
        by_chunk.values(),
        key=lambda c: (-c.score, c.path,
                       c.locator.get("line_start", 0) or 0,
                       c.locator.get("row_start", 0) or 0,
                       c.chunk_kind, c.chunk_id),
    )
    return _collapse_overlaps(ranked, config)


def _collapse_overlaps(ranked: list[Candidate],
                       config: RankingConfig) -> list[Candidate]:
    """Drop redundant candidates: same unit keeps the best chunk plus at
    most one complementary kind (signature AND body is complementary;
    two bodies of one unit are redundant)."""
    seen_units: dict[str, set[str]] = {}
    out: list[Candidate] = []
    for cand in ranked:
        kinds = seen_units.setdefault(cand.unit_id, set())
        complementary = {"symbol_signature", "symbol_body", "docstring",
                         "file_outline"}
        if cand.chunk_kind in kinds:
            continue  # exact duplicate kind for same unit
        if len(kinds) >= 2 and cand.chunk_kind in complementary:
            continue  # keep at most two complementary views per unit
        kinds.add(cand.chunk_kind)
        out.append(cand)
    return out
