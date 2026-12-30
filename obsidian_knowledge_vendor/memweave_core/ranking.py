"""Rank eligible records, not chunks. Retain scores and ranks for explain output."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .primitives import RawSearchRow

Boost = Callable[[str, RawSearchRow | None, RawSearchRow | None], float]


def _rrf(rank: int | None) -> float:
    return 0.0 if rank is None else 0.5 * 61 / (60 + rank)


@dataclass
class Ranking:
    rows: list[RawSearchRow]
    vector_ranks: dict[str, int] = field(default_factory=dict)
    text_ranks: dict[str, int] = field(default_factory=dict)
    extra_ranks: dict[str, int] = field(default_factory=dict)
    boosts: dict[str, float] = field(default_factory=dict)


def fuse(
    vectors: list[RawSearchRow],
    keywords: list[RawSearchRow],
    *,
    keep: Callable[[str], bool] = lambda _: True,
    weights: tuple[float, float] | None = None,
    vector_only: bool = False,
    boost: Boost | None = None,
    extra: list[RawSearchRow] | None = None,
) -> Ranking:
    """Fuse note ranks, optionally adding an independent ordered list to RRF.

    Extra candidates vote by rank, never by raw score. They do not change
    vector-only retrieval or the two-signal weighted scoring contract.
    """

    def best(rows: list[RawSearchRow]) -> dict[str, RawSearchRow]:
        eligible: dict[str, RawSearchRow] = {}
        for row in rows:
            if keep(row.path):
                eligible.setdefault(row.path, row)
        return eligible

    semantic = best(vectors)
    lexical = {} if vector_only else best(keywords)
    result = Ranking([])
    if weights is None or vector_only:
        result.vector_ranks = {key: rank for rank, key in enumerate(semantic, 1)}
        result.text_ranks = {key: rank for rank, key in enumerate(lexical, 1)}
    if vector_only:
        result.rows = list(semantic.values())
        return result
    additional = best(extra) if extra and weights is None else {}
    result.extra_ranks = {key: rank for rank, key in enumerate(additional, 1)}
    for key, row in (additional | semantic | lexical).items():
        vector = semantic[key].score if key in semantic else None
        text = lexical[key].score if key in lexical else None
        if weights is None:
            score = _rrf(result.vector_ranks.get(key)) + _rrf(result.text_ranks.get(key))
            score += _rrf(result.extra_ranks.get(key))
        else:
            score = weights[0] * (vector or 0.0) + weights[1] * (text or 0.0)
        if boost is not None:
            result.boosts[key] = boost(key, semantic.get(key), lexical.get(key))
            score *= result.boosts[key]
        result.rows.append(replace(row, score=score, vector_score=vector, text_score=text))
    result.rows.sort(key=lambda row: row.score, reverse=True)
    return result
