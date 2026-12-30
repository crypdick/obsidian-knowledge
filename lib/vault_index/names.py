"""Retrieve note names independently of the top keyword and vector chunks."""

from __future__ import annotations

import re
from collections.abc import Callable

import aiosqlite
import yaml
from note_frontmatter import frontmatter_envelope

from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow


def _normalize(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold().removesuffix(".md")))


def _aliases(text: str) -> list[str]:
    try:
        header = frontmatter_envelope(text)
        data = yaml.safe_load(header["yaml"]) if header else None
    except (ValueError, yaml.YAMLError, RecursionError):
        return []
    if not isinstance(data, dict):
        return []
    values = data.get("aliases", data.get("alias"))
    if isinstance(values, str):
        return [values]
    return [v for v in values if isinstance(v, str)] if isinstance(values, list) else []


_READY = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='note_names'"
_INSERT = "INSERT OR IGNORE INTO note_names(path, name, source, model, id) VALUES (?, ?, ?, ?, ?)"


def _rows(path: str, source: str, model: str, chunk_id: str, text: str) -> list[tuple[str, ...]]:
    names = [path.rsplit("/", 1)[-1], *_aliases(text)]
    return [(path, _normalize(name), source, model, chunk_id) for name in names]


class NameIndex:
    """Maintain derived names alongside the file's chunks, including on deletion."""

    async def install(self, db: aiosqlite.Connection) -> None:
        if await db.execute_fetchall(_READY):
            return
        # Publish the table and its initial contents atomically. Read existing
        # FTS text rather than opening notes or decoding stored JSON embeddings.
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            """CREATE TABLE note_names (
                path TEXT, name TEXT, source TEXT, model TEXT, id TEXT,
                PRIMARY KEY(path, name)
            ) WITHOUT ROWID"""
        )
        await db.execute(
            """CREATE TRIGGER drop_note_names AFTER DELETE ON chunks WHEN old.start_line = 1 BEGIN
                   DELETE FROM note_names WHERE path = old.path;
               END"""
        )
        async with db.execute(
            "SELECT path, source, model, id, text FROM chunks_fts WHERE start_line = 1 ORDER BY rowid"
        ) as cursor:
            while batch := await cursor.fetchmany(256):
                await db.executemany(
                    _INSERT,
                    [
                        item
                        for path, source, model, key, text in batch
                        for item in _rows(path, source, model, key, text)
                    ],
                )
        await db.commit()

    async def replace(
        self, db: aiosqlite.Connection, path: str, source: str, model: str, chunk_id: str, text: str
    ) -> None:
        # The writer deletes previous chunks (and hence names) before replacement.
        await db.executemany(_INSERT, _rows(path, source, model, chunk_id, text))


async def name_candidates(
    db: aiosqlite.Connection,
    query: str,
    model: str,
    source: str | None,
    prefix: str,
    keep: Callable[[str], bool],
    limit: int,
) -> list[RawSearchRow]:
    needle = _normalize(query.strip())
    if not needle or not await db.execute_fetchall(_READY):
        return []
    # Shortest matching name wins: exact, then whole-word phrases. Filter
    # eligibility before the cutoff so hidden paths cannot crowd out matches.
    rows = []
    async with db.execute(
        """SELECT path, source, id, min(length(name)) FROM note_names
           WHERE model = ? AND (? IS NULL OR source = ?) AND instr(path, ?) = 1
             AND (name = ? OR (length(?) >= 3 AND instr(' ' || name || ' ', ?)))
           GROUP BY path ORDER BY min(length(name)), path""",
        (model, source, source, prefix, needle, needle, f" {needle} "),
    ) as cursor:
        async for path, origin, key, _ in cursor:
            if keep(path):
                rows.append(RawSearchRow(key, path, origin, 1, 1, "", 0.0))
                if len(rows) == limit:
                    break
    return rows
