"""Use sqlite-vec's native nearest-neighbor scan for hybrid retrieval."""

from __future__ import annotations

import re
import sqlite3
import struct
from collections.abc import Callable
from pathlib import Path

import aiosqlite
from markdown_spans import markdown_text

from lib.vault_index.ann import shortlist
from lib.vault_index.excerpts import Evidence
from lib.vault_index.models import Fusion, SearchDiagnostics
from lib.vault_index.names import name_candidates
from lib.vault_index.search_budget import measure
from lib.vault_index.vector_mirror import MIRROR
from obsidian_knowledge_vendor.memweave import HybridConfig
from obsidian_knowledge_vendor.memweave.search.keyword import KeywordSearch
from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow
from obsidian_knowledge_vendor.memweave_core.ranking import fuse
from obsidian_knowledge_vendor.memweave_core.vectors import read_vectors


class CandidateBudgetError(RuntimeError):
    """Bounded chunk retrieval cannot establish an eligible document pool."""


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", text.casefold()))


def _title_terms(path: str, rows: tuple[RawSearchRow | None, ...]) -> set[str]:
    # Only inspect retrieved evidence, never load extra files during ranking.
    terms = _terms(Path(path).stem)
    for row in rows:
        if row is not None and "#" in row.text:
            for heading in re.findall(r"^ {0,3}#{1,6}[ \t]+(.+)$", markdown_text(row.text), re.MULTILINE):
                terms.update(_terms(heading))
    return terms


class IndexedHybridSearch:
    """Combine the best semantic and lexical hits for each eligible note."""

    def __init__(
        self,
        config: HybridConfig,
        keep: Callable[[str], bool] = lambda _path: True,
        *,
        path_prefix: str = "",
        fusion: Fusion = "rrf",
        vector_only: bool = False,
        heading_boost: float = 1.0,
        diagnostics: SearchDiagnostics | None = None,
        evidence: Evidence | None = None,
    ):
        self.config = config
        self.keep = keep
        self.path_prefix = path_prefix
        self.fusion = fusion
        self.vector_only = vector_only
        self.heading_boost = heading_boost
        self.diagnostics = diagnostics or SearchDiagnostics()
        self.evidence = evidence or Evidence()
        self.boosts: dict[str, float] = {}
        self.vector_ranks: dict[str, int] = {}
        self.name_ranks: dict[str, int] = {}
        self.text_ranks: dict[str, int] = {}

    def _fuse_notes(
        self, vectors: list[RawSearchRow], keywords: list[RawSearchRow], names: list[RawSearchRow], query: str
    ) -> list[RawSearchRow]:
        # NOTE: docs/CLI.md "JSON search output" documents the score components.
        terms = _terms(query) if self.heading_boost > 1 else set()

        def boost(path: str, semantic: RawSearchRow | None, lexical: RawSearchRow | None) -> float:
            title = _title_terms(path, (semantic, lexical))
            return 1 + (self.heading_boost - 1) * len(terms & title) / len(terms)

        ranking = fuse(
            vectors,
            keywords,
            keep=self.keep,
            extra=names,
            vector_only=self.vector_only,
            weights=None if self.fusion == "rrf" else (self.config.vector_weight, self.config.text_weight),
            boost=boost if terms else None,
        )
        self.vector_ranks = ranking.vector_ranks
        self.text_ranks = ranking.text_ranks
        self.name_ranks = ranking.extra_ranks
        self.boosts = ranking.boosts
        return ranking.rows

    async def search(
        self,
        db: aiosqlite.Connection,
        query: str,
        query_vec: list[float] | None,
        model: str,
        limit: int,
        *,
        source_filter: str | None = None,
    ) -> list[RawSearchRow]:
        keyword = KeywordSearch(path_prefix=self.path_prefix)
        if query_vec is None:
            try:
                await db.execute("SELECT vec_version()")
            except sqlite3.OperationalError as exc:
                if "no such function" not in str(exc):
                    raise
                raise ValueError("chunks_vec extension unavailable") from exc
            raise ValueError("VectorSearch requires a query_vec (got None)")

        # NOTE: docs/ARCHITECTURE.md documents the bounded candidate pool.
        # Never fall back to exhaustive Python/JSON vector retrieval. Indexer
        # disables vendor expansion; this strategy owns chunk-pool growth.
        # Each expansion repeats a full nearest-neighbor scan. Start with room
        # for four chunks per document in the normal 50-document shortlist.
        pool = min(4096, max(200, limit * self.config.candidate_multiplier))

        stats = self.diagnostics
        timings = stats.timings_ms
        names = []
        if not self.vector_only and self.fusion == "rrf":
            with measure(timings, "name"):
                names = await name_candidates(
                    db, query, model, source_filter, self.path_prefix, self.keep, limit
                )
            if names:
                stats.candidates["name"] = len(names)
        while True:
            with measure(timings, "vector"):
                vector_rows = await self.vector_rows(
                    db, query_vec, model, pool, source_filter, self.path_prefix, stats
                )
            keyword_rows = []
            if not self.vector_only:
                with measure(timings, "keyword"):
                    keyword_rows = await keyword.search(
                        db, query, None, model, pool, source_filter=source_filter
                    )
                stats.candidates["keyword"] = len(keyword_rows)
            # Eligibility and document identity precede both strategy and vendor
            # cutoffs. Expand only when excluded/repeated chunks consumed the pool.
            with measure(timings, "deduplication" if self.vector_only else "fusion"):
                documents = self._fuse_notes(vector_rows, keyword_rows, names, query)
            stats.candidates.update(vector=len(vector_rows), notes=len(documents))
            stats.pool_size = pool
            stats.pool_saturated = len(vector_rows) == pool or len(keyword_rows) == pool
            if len(documents) >= min(limit, 4096) or not stats.pool_saturated:
                self.evidence.collect(vector_rows, keyword_rows)
                return documents[:limit]
            if pool == 4096:
                raise CandidateBudgetError("eligible document candidate budget exhausted")
            pool = min(4096, pool * 2)

    @staticmethod
    async def vector_rows(
        db: aiosqlite.Connection,
        query_vec: list[float],
        model: str,
        pool: int,
        source_filter: str | None,
        path_prefix: str,
        diagnostics: SearchDiagnostics | None = None,
    ) -> list[RawSearchRow]:
        blob = struct.pack(f"<{len(query_vec)}f", *query_vec)
        mirror = MIRROR.get()
        if mirror is not None:
            mounted = await mirror.mount(db)
            if diagnostics is not None:
                stage = mirror.stage if mounted else "cache_disk"
                diagnostics.timings_ms[stage] = mirror.elapsed
        ids = await shortlist(db, blob, pool, model, source_filter, path_prefix)
        if diagnostics is not None:
            diagnostics.accelerator = "ann" if ids is not None else "exact"
        return await read_vectors(db, blob, pool, model, source_filter, path_prefix, ids)
