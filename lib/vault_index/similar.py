"""Find related notes from cached embeddings only, in one read snapshot."""

from __future__ import annotations

import asyncio
import math
import sqlite3
import struct
import time
from pathlib import Path

import aiosqlite
import sqlite_vec  # type: ignore[import-untyped]  # Native extension ships no annotations.

from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.excerpts import Evidence
from lib.vault_index.filters import apply_filters, path_passes
from lib.vault_index.index_policy import indexable
from lib.vault_index.index_state import embedding_settings, vector_issue
from lib.vault_index.indexer import search_path_prefix
from lib.vault_index.models import Hit, SearchDiagnostics, SearchReport
from lib.vault_index.search_budget import COMMAND_DEADLINE, measure
from lib.vault_index.vector_search import IndexedHybridSearch


async def _centroid(db: aiosqlite.Connection, seed: Path, model: str) -> list[float]:
    """Average unit chunk vectors, then normalize for the cosine KNN query."""
    total: list[float] = []
    async with db.execute(
        """SELECT v.embedding FROM chunks c JOIN chunks_vec v ON v.id = c.id
           WHERE c.path = ? AND c.model = ?""",
        (str(seed), model),
    ) as rows:
        async for (blob,) in rows:
            values = struct.unpack(f"<{len(blob) // 4}f", blob)
            if not total:
                total = [0.0] * len(values)
            for i, value in enumerate(values):
                total[i] += value
    norm = math.hypot(*total)
    if not norm or not math.isfinite(norm):
        raise ValueError("note has no usable indexed vector")
    return [value / norm for value in total]


async def _neighbors(
    db: aiosqlite.Connection,
    vault: Path,
    seed: Path,
    prefix: str,
    config: VaultIndexConfig,
    all_paths: bool,
    evidence: Evidence,
    details: SearchDiagnostics,
) -> list[Hit]:
    model = embedding_settings()[0]
    timings = details.timings_ms
    with measure(timings, "centroid"):
        vector = await _centroid(db, seed, model)
    target = min(4096, max(50, config.top_k * 5))
    pool = min(4096, max(200, target))
    while True:
        with measure(timings, "vector"):
            rows = await IndexedHybridSearch.vector_rows(db, vector, model, pool, None, prefix, details)
        with measure(timings, "filtering"):
            hits: dict[str, Hit] = {}
            for row in rows:
                path = Path(row.path).relative_to(vault).as_posix()
                if (
                    row.path == str(seed)
                    or path in hits
                    or not (all_paths or path_passes(path, config.digest))
                ):
                    continue
                if indexable(vault, path, config):
                    hits[path] = Hit(path=path, score=round(row.score * 100, 1), vector_score=row.score)
                if len(hits) >= target:
                    break
        if len(hits) >= target or len(rows) < pool:
            details.pool_size = pool
            details.pool_saturated = len(rows) == pool
            details.candidates.update(vector=len(rows), notes=len(hits))
            evidence.collect(rows, [])
            return list(hits.values())
        if pool == 4096:
            raise ValueError("similar note candidate budget exhausted; narrow --path")
        pool = min(4096, pool * 2)


def similar_notes(
    vault: Path,
    cache: Path,
    config: VaultIndexConfig,
    query: str,
    *,
    top_k: int | None,
    path: str | None,
    all_paths: bool,
    explain: bool = False,
) -> SearchReport:
    """Use the selected generation without probing or invoking an embedding service."""
    begin = time.monotonic()
    details = SearchDiagnostics()
    evidence = Evidence()
    relative = Path(query).as_posix()
    if not indexable(vault, relative, config) or not (all_paths or path_passes(relative, config.digest)):
        raise ValueError("expected an eligible vault-relative Markdown note")
    if issue := vector_issue(cache):
        raise ValueError(f"similar notes require a ready vector index: {issue}")
    config = config.model_copy(update={"top_k": top_k or config.top_k})
    prefix = search_path_prefix(vault, path)
    # No keyword fallback: allow cold vector scans the whole command budget.
    deadline = COMMAND_DEADLINE.get() or math.inf

    async def read() -> list[Hit]:
        uri = (cache / "index.sqlite").as_uri() + "?mode=ro"
        async with aiosqlite.connect(uri, uri=True) as db:
            await db.enable_load_extension(True)
            await db.load_extension(sqlite_vec.loadable_path())
            await db.enable_load_extension(False)
            await db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            await db.execute("BEGIN")
            return await _neighbors(db, vault, vault / relative, prefix, config, all_paths, evidence, details)

    try:
        candidates = asyncio.run(read())
    except sqlite3.Error as exc:
        raise ValueError(f"similar note lookup failed: {exc}") from exc
    with measure(details.timings_ms, "filtering"):
        hits = apply_filters(candidates, config, override_digest_filter=all_paths)
    with measure(details.timings_ms, "excerpts"):
        hits = evidence.attach(vault, hits, "")
    details.timings_ms["total"] = (time.monotonic() - begin) * 1000
    return SearchReport(
        mode="similar", degraded_reason=None, hits=hits, diagnostics=details if explain else None
    )
