"""Use sqlite-vec's native nearest-neighbor scan for hybrid retrieval."""

from __future__ import annotations

import sqlite3
import struct
from collections.abc import Callable
from dataclasses import replace

import aiosqlite

from lib.vault_index.models import Fusion
from obsidian_knowledge_vendor.memweave import HybridConfig
from obsidian_knowledge_vendor.memweave.search.keyword import KeywordSearch
from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow


class CandidateBudgetError(RuntimeError):
    """Bounded chunk retrieval cannot establish an eligible document pool."""


def _rrf(rank: int | None) -> float:
    # NOTE: docs/configuration.md describes normalization and min_score.
    # Each list contributes at most half, with RRF smoothing constant 60.
    return 0.0 if rank is None else 0.5 * 61 / (60 + rank)


class IndexedHybridSearch:
    """Combine the best semantic and lexical hits for each eligible note."""

    def __init__(
        self,
        config: HybridConfig,
        keep: Callable[[str], bool] = lambda _path: True,
        *,
        path_prefix: str = "",
        fusion: Fusion = "weighted",
    ):
        self.config = config
        self.keep = keep
        self.path_prefix = path_prefix
        self.fusion = fusion
        self.vector_ranks: dict[str, int] = {}
        self.text_ranks: dict[str, int] = {}

    def _fuse_notes(self, vectors: list[RawSearchRow], keywords: list[RawSearchRow]) -> list[RawSearchRow]:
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
        lexical = best(keywords)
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
                return await keyword.search(db, query, None, model, limit, source_filter=source_filter)
            raise ValueError("VectorSearch requires a query_vec (got None)")

        # NOTE: docs/ARCHITECTURE.md documents the bounded candidate pool.
        # Never fall back to exhaustive Python/JSON vector retrieval. Indexer
        # disables vendor expansion; this strategy owns chunk-pool growth.
        # Each expansion repeats a full nearest-neighbor scan. Start with room
        # for four chunks per document in the normal 50-document shortlist.
        pool = min(4096, max(200, limit * self.config.candidate_multiplier))

        while True:
            vector_rows = await self.vector_rows(db, query_vec, model, pool, source_filter, self.path_prefix)
            keyword_rows = await keyword.search(db, query, None, model, pool, source_filter=source_filter)
            # Eligibility and document identity precede both strategy and vendor
            # cutoffs. Expand only when excluded/repeated chunks consumed the pool.
            documents = self._fuse_notes(vector_rows, keyword_rows)
            if len(documents) >= min(limit, 4096) or (len(vector_rows) < pool and len(keyword_rows) < pool):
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
