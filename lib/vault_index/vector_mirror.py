"""One optional, bounded vector mirror per serial search process."""

from __future__ import annotations

import re
import sqlite3
from contextvars import ContextVar
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import aiosqlite
import sqlite_vec  # type: ignore[import-untyped]  # Native extension ships no annotations.

MAX_BYTES = 512 * 1024 * 1024
_LAYOUT = re.compile(
    r"CREATE VIRTUAL TABLE chunks_vec USING vec0\(\s*id\s+TEXT PRIMARY KEY,\s*embedding FLOAT\[(\d+)\]\s*\)",
    re.IGNORECASE,
)


class VectorMirror:
    """Cache only vec0 pages. Never serve text or eligibility from the mirror."""

    def __init__(self) -> None:
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.connection: sqlite3.Connection | None = None
        self.identity: tuple[Path, int, int] | None = None
        self.version = -1
        self.hit = False
        self.elapsed = 0.0

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _current(self, path: Path) -> bool:
        stat = path.stat()
        return (
            self.connection is not None
            and self.identity == (path, stat.st_dev, stat.st_ino)
            and self.version == self.connection.execute("PRAGMA disk.data_version").fetchone()[0]
        )

    def prepare(self, path: Path) -> None:
        """Check before the query opens its read snapshot. Fail open to the disk index."""
        started = perf_counter()
        self.hit = False
        try:
            if self._current(path):
                self.hit = True
                return
            self.close()
            stat = path.stat()
            self.identity = (path, stat.st_dev, stat.st_ino)
            db = self.connection = sqlite3.connect(self.uri, uri=True)
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.execute("ATTACH DATABASE ? AS disk", (path.as_uri() + "?mode=ro",))
            with db:
                db.execute("BEGIN")
                self.version = db.execute("PRAGMA disk.data_version").fetchone()[0]
                self._copy(db)
        except (OSError, sqlite3.Error):
            self.close()
        finally:
            self.elapsed = (perf_counter() - started) * 1000

    @staticmethod
    def _copy(db: sqlite3.Connection) -> None:
        # sqlite-vec 0.1.x: copy complete storage blocks, including validity masks
        # and physical row order. Decoding each virtual row costs minutes on large
        # files. Do not execute DDL from the index or modify its shadow tables.
        row = db.execute("SELECT sql FROM disk.sqlite_master WHERE name='chunks_vec'").fetchone()
        match = _LAYOUT.fullmatch(row[0]) if row else None
        if not match:
            raise sqlite3.DatabaseError("unsupported vector layout")
        size = db.execute("SELECT sum(length(vectors)) FROM disk.chunks_vec_vector_chunks00").fetchone()[0]
        if not size or size > MAX_BYTES:
            raise sqlite3.DatabaseError("vector mirror outside memory budget")
        dims = int(match[1])
        db.execute(
            f"CREATE VIRTUAL TABLE chunks_vec USING vec0(id TEXT PRIMARY KEY, embedding FLOAT[{dims}])"
        )
        db.execute("INSERT INTO main.chunks_vec_chunks SELECT * FROM disk.chunks_vec_chunks")
        db.execute("INSERT INTO main.chunks_vec_rowids SELECT * FROM disk.chunks_vec_rowids")
        db.execute(
            "INSERT INTO main.chunks_vec_vector_chunks00 SELECT * FROM disk.chunks_vec_vector_chunks00"
        )

    async def mount(self, db: aiosqlite.Connection) -> bool:
        """Pin the real query snapshot before rechecking the same monitor connection."""
        try:
            databases = list(await db.execute_fetchall("PRAGMA database_list"))
            if any(row[1] == "mirror" for row in databases):
                return True
            await db.execute_fetchall("SELECT 1 FROM main.sqlite_master LIMIT 1")
            if not self._current(Path(databases[0][2])):
                return False
            await db.execute("ATTACH DATABASE ? AS mirror", (self.uri,))
            await db.execute_fetchall("SELECT 1 FROM mirror.chunks_vec LIMIT 0")
            await db.execute(
                "CREATE TEMP VIEW chunks_vec AS SELECT id,embedding,distance,k FROM mirror.chunks_vec"
            )
        except (OSError, sqlite3.Error):
            return False
        return True


MIRROR: ContextVar[VectorMirror | None] = ContextVar("vector_mirror", default=None)
