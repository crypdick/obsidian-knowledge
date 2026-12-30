"""Binary-quantized candidate selection for exact sqlite-vec reranking."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import aiosqlite

from lib.vault_index.index_lock import index_lock
from lib.vault_index.models import IndexBusyError

logger = logging.getLogger(__name__)

# NOTE: docs/ANN.md documents tuning, startup, and the exact-query override.
MIN_CHUNKS = 4096
OVERFETCH = 8
MAX_CANDIDATES = 4096

# The primary writer replaces chunks and their float vectors in one transaction.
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


def refresh_ann(cache: Path) -> None:
    """Refresh after the queue drains. Never withhold a generation for an accelerator."""
    if os.environ.get("OBSIDIAN_KNOWLEDGE_ANN") == "exact":
        return
    uri = (cache / "index.sqlite").as_uri() + "?mode=rw"
    try:
        import sqlite_vec  # type: ignore[import-untyped]  # Native extension ships no annotations.

        with (
            index_lock(cache, exclusive=True),
            closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db,
        ):
            if db.execute("SELECT count(*) FROM chunks").fetchone()[0] < MIN_CHUNKS:
                return
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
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
            db.commit()
    except (ImportError, OSError, AttributeError, IndexBusyError, sqlite3.Error):
        logger.warning("ANN refresh failed; exact search remains available", exc_info=True)


async def shortlist(
    db: aiosqlite.Connection,
    blob: bytes,
    pool: int,
    model: str,
    source_filter: str | None,
    path_prefix: str,
) -> str | None:
    """Return JSON IDs for the exact KNN filter, or None to keep exact retrieval."""
    if os.environ.get("OBSIDIAN_KNOWLEDGE_ANN") == "exact" or pool >= MAX_CANDIDATES:
        return None
    limit = min(MAX_CANDIDATES, OVERFETCH * pool)
    try:
        if not await db.execute_fetchall("SELECT 1 FROM sqlite_master WHERE name='ann_signs'"):
            return None
        if await db.execute_fetchall("SELECT 1 FROM ann_signs WHERE bits IS NULL LIMIT 1"):
            return None
        # Match the exact branch's literal, binary directory range. A trailing
        # slash advances to '0' for the exclusive upper bound.
        upper = path_prefix[:-1] + chr(ord(os.sep) + 1)
        rows = await db.execute_fetchall(
            """SELECT id FROM ann_signs
               WHERE model = ? AND (? IS NULL OR source = ?)
                 AND (? = '' OR (path >= ? AND path < ?))
               ORDER BY vec_distance_hamming(vec_bit(bits), vec_quantize_binary(?))
               LIMIT ?""",
            (model, source_filter or None, source_filter, path_prefix, path_prefix, upper, blob, limit),
        )
    except sqlite3.Error as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            raise
        logger.warning("ANN unavailable; retrying with exact vectors", exc_info=True)
        return None
    ids = [row[0] for row in rows]
    return json.dumps(ids) if len(ids) == limit else None
