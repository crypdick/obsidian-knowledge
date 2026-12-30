"""Use sqlite-vec's native nearest-neighbor scan for hybrid retrieval."""

from __future__ import annotations

import re
import sqlite3
import struct
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import aiosqlite
from markdown_spans import markdown_text

from lib.vault_index.ann import shortlist
from lib.vault_index.excerpts import Evidence
from lib.vault_index.models import Fusion, SearchDiagnostics
from lib.vault_index.search_budget import measure
from obsidian_knowledge_vendor.memweave import HybridConfig
from obsidian_knowledge_vendor.memweave.search.keyword import KeywordSearch
from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow


class CandidateBudgetError(RuntimeError):
    """Bounded chunk retrieval cannot establish an eligible document pool."""


def _rrf(rank: int | None) -> float:
    # NOTE: docs/configuration.md describes normalization and min_score.
    # Each list contributes at most half, with RRF smoothing constant 60.
    return 0.0 if rank is None else 0.5 * 61 / (60 + rank)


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
        self.text_ranks: dict[str, int] = {}

    def _fuse_notes(
        self, vectors: list[RawSearchRow], keywords: list[RawSearchRow], query: str = ""
    ) -> list[RawSearchRow]:
        # NOTE: docs/CLI.md "JSON search output" documents the score components.
        # Both lists arrive best-first. Repeated chunks must neither vote
        # twice nor prevent a match in another paragraph contributing.
        def best(rows: list[RawSearchRow]) -> dict[str, RawSearchRow]:
            notes: dict[str, RawSearchRow] = {}
            for row in rows:
                if self.keep(row.path):
                    notes.setdefault(row.path, row)
            return notes

        semantic = best(vectors)
        if self.vector_only:
            self.vector_ranks = {path: rank for rank, path in enumerate(semantic, 1)}
            return list(semantic.values())
        lexical = best(keywords)
        terms = _terms(query) if self.heading_boost > 1 else set()
        if self.fusion == "rrf":
            self.vector_ranks = {path: rank for rank, path in enumerate(semantic, 1)}
            self.text_ranks = {path: rank for rank, path in enumerate(lexical, 1)}
        fused = []
        for path, row in (semantic | lexical).items():
            vector_score = semantic[path].score if path in semantic else None
            text_score = lexical[path].score if path in lexical else None
            if self.fusion == "rrf":
                score = _rrf(self.vector_ranks.get(path)) + _rrf(self.text_ranks.get(path))
            else:
                score = self.config.vector_weight * (vector_score or 0.0) + self.config.text_weight * (
                    text_score or 0.0
                )
            if terms:
                title = _title_terms(path, (semantic.get(path), lexical.get(path)))
                self.boosts[path] = 1 + (self.heading_boost - 1) * len(terms & title) / len(terms)
                score *= self.boosts[path]
            fused.append(replace(row, score=score, vector_score=vector_score, text_score=text_score))
        return sorted(fused, key=lambda row: row.score, reverse=True)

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
                documents = self._fuse_notes(vector_rows, keyword_rows, query)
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
        params: list[object] = [blob, pool, model, source_filter or None, source_filter or None]
        # Keep unscoped eligibility on the covering model index. For a subtree,
        # SQLite otherwise prefers that same index and reads every chunk's path.
        eligible = "SELECT id FROM chunks WHERE model = ? AND (? IS NULL OR source = ?)"
        if path_prefix:
            # Half-open range from "dir/" to "dir0" in SQLite's binary ordering.
            upper = path_prefix[:-1] + chr(ord(path_prefix[-1]) + 1)
            eligible = """
                SELECT id FROM chunks INDEXED BY idx_chunks_path
                WHERE model = ? AND (? IS NULL OR source = ?) AND path >= ? AND path < ?
            """
            params.extend([path_prefix, upper])
        ids = await shortlist(db, blob, pool, model, source_filter, path_prefix)
        if diagnostics is not None:
            diagnostics.accelerator = "ann" if ids is not None else "exact"
        if ids is not None:
            eligible = "SELECT value FROM json_each(?)"
            params = [blob, pool, ids]
        sql = f"""
            WITH nearest AS MATERIALIZED (
                SELECT id, distance FROM chunks_vec
                WHERE embedding MATCH ? AND k = ?
                  AND id IN ({eligible})
            )
            SELECT c.id, c.path, c.source, c.start_line, c.end_line, c.text,
                   1 - n.distance * n.distance / 2.0 AS score
            FROM nearest n JOIN chunks c ON c.id = n.id
            ORDER BY score DESC
        """  # noqa: S608 -- only fixed SQL fragments; all inputs are bound.
        vector_rows = []
        async with db.execute(sql, params) as cursor:
            async for row in cursor:
                chunk_id, path, source, start_line, end_line, text, score = row
                vector_rows.append(
                    RawSearchRow(
                        chunk_id=chunk_id,
                        path=path,
                        source=source,
                        start_line=start_line,
                        end_line=end_line,
                        text=text,
                        score=score,
                        vector_score=score,
                    )
                )
        return vector_rows
