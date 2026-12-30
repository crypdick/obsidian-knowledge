"""Binary-quantized candidate selection for exact sqlite-vec reranking."""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import aiosqlite

from lib.vault_index.index_lock import index_lock
from lib.vault_index.models import IndexBusyError
from obsidian_knowledge_vendor.memweave_core import vectors

logger = logging.getLogger(__name__)

# NOTE: docs/ANN.md documents tuning, startup, and the exact-query override.
MIN_CHUNKS = vectors.MIN_CHUNKS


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
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            vectors.refresh(db, MIN_CHUNKS)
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
    if os.environ.get("OBSIDIAN_KNOWLEDGE_ANN") == "exact":
        return None
    return await vectors.shortlist(db, blob, pool, model, source_filter, path_prefix)
