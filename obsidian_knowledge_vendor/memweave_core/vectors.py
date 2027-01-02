"""Binary sign shortlist, exact cosine rerank and similarity on the Memweave schema."""

from __future__ import annotations

import json
import math
import sqlite3
import struct

import aiosqlite

from .int8 import compact, pack, unpack
from .primitives import RawSearchRow

MIN_CHUNKS = 4096
OVERFETCH = 8
MAX_CANDIDATES = 4096

# The primary writer replaces chunks and their int8 vectors in one transaction.
# Triggers need no extension, even for keyword-only writers. A NULL signature
# invalidates the whole shortlist until the worker processes the changed IDs.
_INSTALL = """
CREATE TABLE ann_signs (
    id TEXT PRIMARY KEY, path TEXT NOT NULL, model TEXT NOT NULL, source TEXT NOT NULL, bits BLOB
);
CREATE INDEX ann_pending ON ann_signs(id) WHERE bits IS NULL;
CREATE TRIGGER ann_drop AFTER DELETE ON chunks BEGIN
    DELETE FROM ann_signs WHERE id = old.id;
END;
CREATE TRIGGER ann_insert AFTER INSERT ON chunks BEGIN
    INSERT OR REPLACE INTO ann_signs(id, path, model, source)
        VALUES (new.id, new.path, new.model, new.source);
END;
CREATE TRIGGER ann_change AFTER UPDATE ON chunks BEGIN
    DELETE FROM ann_signs WHERE id = old.id;
    INSERT OR REPLACE INTO ann_signs(id, path, model, source)
        VALUES (new.id, new.path, new.model, new.source);
END;
INSERT INTO ann_signs(id, path, model, source) SELECT id, path, model, source FROM chunks;
"""


def refresh(db: sqlite3.Connection, min_chunks: int = MIN_CHUNKS) -> None:
    """Call between transactions, with sqlite-vec loaded. Roll back failed installs."""
    with db:
        if db.execute("SELECT count(*) FROM chunks").fetchone()[0] < min_chunks:
            return
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ann_signs'").fetchone():
            # executescript commits any previous transaction; begin inside it.
            db.executescript("BEGIN IMMEDIATE;" + _INSTALL)
        else:
            db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE ann_signs SET bits = (
                   SELECT vec_quantize_binary(embedding) FROM chunks_vec WHERE id = ann_signs.id
               ) WHERE bits IS NULL"""
        )


def shortlist_query(
    blob: bytes, pool: int, model: str, source_filter: str | None, path_prefix: str
) -> tuple[str, tuple[object, ...], int]:
    limit = min(MAX_CANDIDATES, OVERFETCH * pool)
    upper = path_prefix[:-1] + chr(ord(path_prefix[-1]) + 1) if path_prefix else ""
    sql = """SELECT id FROM ann_signs
             WHERE model = ? AND (? IS NULL OR source = ?)
               AND (? = '' OR (path >= ? AND path < ?))
             ORDER BY vec_distance_hamming(vec_bit(bits), vec_quantize_binary(?))
             LIMIT ?"""
    return (
        sql,
        (model, source_filter or None, source_filter, path_prefix, path_prefix, upper, blob, limit),
        limit,
    )


READY = "SELECT 1 FROM sqlite_master WHERE name='ann_signs'"
PENDING = "SELECT 1 FROM ann_signs WHERE bits IS NULL LIMIT 1"


async def shortlist(
    db: aiosqlite.Connection,
    blob: bytes,
    pool: int,
    model: str,
    source_filter: str | None,
    path_prefix: str,
) -> str | None:
    if pool >= MAX_CANDIDATES:
        return None
    try:
        if not await db.execute_fetchall(READY) or await db.execute_fetchall(PENDING):
            return None
        sql, params, limit = shortlist_query(blob, pool, model, source_filter, path_prefix)
        rows = await db.execute_fetchall(sql, params)
    except sqlite3.Error as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            raise
        return None
    return json.dumps([row[0] for row in rows]) if len(rows) == limit else None


def nearest(
    blob: bytes, pool: int, model: str, source_filter: str | None, path_prefix: str, ids: str | None, *, quantized: bool = False
) -> tuple[str, list[object]]:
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
    if ids is not None:
        eligible = "SELECT value FROM json_each(?)"
        params = [blob, pool, ids]
    operand = "vec_int8(?)" if quantized else "?"
    distance = "n.distance" if quantized else "n.distance * n.distance / 2.0"
    sql = f"""
        WITH nearest AS MATERIALIZED (
            SELECT id, distance FROM chunks_vec
            WHERE embedding MATCH {operand} AND k = ?
              AND id IN ({eligible})
        )
        SELECT c.id, c.path, c.source, c.start_line, c.end_line, c.text,
               1 - {distance} AS score
        FROM nearest n JOIN chunks c ON c.id = n.id
        ORDER BY score DESC
    """  # noqa: S608 -- only fixed SQL fragments; all inputs are bound.

    return sql, params


async def read_vectors(
    db: aiosqlite.Connection,
    blob: bytes,
    pool: int,
    model: str,
    source_filter: str | None,
    path_prefix: str,
    ids: str | None,
) -> list[RawSearchRow]:
    quantized = await compact(db)
    if quantized:
        blob = pack(struct.unpack(f"<{len(blob)//4}f", blob))
    sql, params = nearest(blob, pool, model, source_filter, path_prefix, ids, quantized=quantized)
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


async def centroid(db: aiosqlite.Connection, seed: str, model: str) -> list[float]:
    """Average unit chunk vectors, then normalize for the cosine KNN query."""
    total: list[float] = []
    quantized = await compact(db)
    async with db.execute(
        """SELECT v.embedding FROM chunks c JOIN chunks_vec v ON v.id = c.id
           WHERE c.path = ? AND c.model = ?""",
        (str(seed), model),
    ) as rows:
        async for (blob,) in rows:
            values = unpack(blob) if quantized else struct.unpack(f"<{len(blob) // 4}f", blob)
            if not total:
                total = [0.0] * len(values)
            for i, value in enumerate(values):
                total[i] += value
    norm = math.hypot(*total)
    if not norm or not math.isfinite(norm):
        raise ValueError("record has no usable indexed vector")
    return [value / norm for value in total]
