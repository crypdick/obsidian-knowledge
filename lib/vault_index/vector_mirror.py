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
    r"CREATE VIRTUAL TABLE chunks_vec USING vec0\(\s*id\s+TEXT PRIMARY KEY,\s*embedding "
    r"(FLOAT|INT8)\[(\d+)\](?: distance_metric=cosine)?\s*\)",
    re.IGNORECASE,
)


class VectorMirror:
    """Cache only vec0 pages. Never serve text or eligibility from the mirror."""

    def __init__(self) -> None:
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.connection: sqlite3.Connection | None = None
        self.identity: tuple[Path, int, int] | None = None
        self.version = -1
        self.stage = "cache_fill"
        self.elapsed = 0.0
        self.signature: tuple[object, ...] = ()
        self.width = 0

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
        self.stage = "cache_fill"
        try:
            if self._current(path):
                self.stage = "cache_hit"
                return
            stat = path.stat()
            identity = (path, stat.st_dev, stat.st_ino)
            if self.connection is not None and self.identity == identity and self._refresh(self.connection):
                self.stage = "cache_update"
                return
            self.close()
            self.identity = identity
            db = self.connection = sqlite3.connect(self.uri, uri=True)
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.execute("ATTACH DATABASE ? AS disk", (path.as_uri() + "?mode=ro",))
            with db:
                db.execute("BEGIN")
                self.version = db.execute("PRAGMA disk.data_version").fetchone()[0]
                self.width = self._copy(db)
                self.signature = self._signature(db)
        except (OSError, sqlite3.Error):
            self.close()
        finally:
            self.elapsed = (perf_counter() - started) * 1000

    @staticmethod
    def _signature(db: sqlite3.Connection) -> tuple[object, ...]:
        return (
            db.execute("PRAGMA disk.schema_version").fetchone()[0],
            db.execute("SELECT value FROM disk.meta WHERE key='memory_index_meta_v1'").fetchone(),
            tuple(db.execute("SELECT DISTINCT model FROM disk.chunks ORDER BY model")),
        )

    def _refresh(self, db: sqlite3.Connection) -> bool:
        with db:
            db.execute("BEGIN")
            version = db.execute("PRAGMA disk.data_version").fetchone()[0]
            if self.signature != self._signature(db):
                return False
            self._check_size(db)
            # The indexer deletes and reinserts even same-ID replacements. vec0
            # allocates monotonically increasing rowids. Compare the compact slot
            # maps, not vector payloads, across any number of intervening commits.
            changed = db.execute(
                """SELECT chunk_id, size, validity, rowids FROM disk.chunks_vec_chunks
                   EXCEPT SELECT * FROM main.chunks_vec_chunks"""
            ).fetchall()
            removed = db.execute(
                """SELECT chunk_id FROM main.chunks_vec_chunks
                   EXCEPT SELECT chunk_id FROM disk.chunks_vec_chunks"""
            ).fetchall()
            if not changed and not removed:
                # Unexplained commit: an out-of-band UPDATE can bypass slot allocation.
                return False
            for (block,) in removed:
                db.execute("DELETE FROM main.chunks_vec_chunks WHERE chunk_id=?", (block,))
                db.execute("DELETE FROM main.chunks_vec_vector_chunks00 WHERE rowid=?", (block,))
            db.execute(
                """DELETE FROM main.chunks_vec_rowids WHERE rowid IN (
                   SELECT rowid FROM main.chunks_vec_rowids EXCEPT SELECT rowid FROM disk.chunks_vec_rowids)"""
            )
            for block, size, validity, slots in changed:
                self._patch_block(db, block, slots)
                db.execute(
                    "INSERT OR REPLACE INTO main.chunks_vec_chunks VALUES (?,?,?,?)",
                    (block, size, validity, slots),
                )
        self.version = version
        return True

    def _patch_block(self, db: sqlite3.Connection, block: int, slots: bytes) -> None:
        previous = db.execute(
            "SELECT rowids FROM main.chunks_vec_chunks WHERE chunk_id=?", (block,)
        ).fetchone()
        table = "chunks_vec_vector_chunks00"
        if previous is None:
            db.execute(
                """INSERT INTO main.chunks_vec_vector_chunks00(_rowid_,rowid,vectors)
                   SELECT _rowid_,rowid,vectors FROM disk.chunks_vec_vector_chunks00 WHERE rowid=?""",
                (block,),
            )
        old = memoryview(previous[0] if previous else bytes(len(slots))).cast("q")
        with (
            db.blobopen(table, "vectors", block, name="disk", readonly=True) as source,
            db.blobopen(table, "vectors", block) as target,
        ):
            for offset, rowid in enumerate(memoryview(slots).cast("q")):
                if rowid == old[offset]:
                    continue
                if rowid:
                    db.execute(
                        "INSERT INTO main.chunks_vec_rowids SELECT * FROM disk.chunks_vec_rowids WHERE rowid=?",
                        (rowid,),
                    )
                if previous:
                    source.seek(offset * self.width)
                    target.seek(offset * self.width)
                    target.write(source.read(self.width))

    @staticmethod
    def _check_size(db: sqlite3.Connection) -> None:
        size = db.execute("SELECT sum(length(vectors)) FROM disk.chunks_vec_vector_chunks00").fetchone()[0]
        if not size or size > MAX_BYTES:
            raise sqlite3.DatabaseError("vector mirror outside memory budget")

    @staticmethod
    def _copy(db: sqlite3.Connection) -> int:
        # sqlite-vec 0.1.x: copy complete storage blocks, including validity masks
        # and physical row order. Decoding each virtual row costs minutes on large
        # files. Do not execute DDL from the index or modify its shadow tables.
        row = db.execute("SELECT sql FROM disk.sqlite_master WHERE name='chunks_vec'").fetchone()
        match = _LAYOUT.fullmatch(row[0]) if row else None
        if not match:
            raise sqlite3.DatabaseError("unsupported vector layout")
        VectorMirror._check_size(db)
        dims = int(match[2])
        quantized = match[1].upper() == "INT8"
        layout = f"INT8[{dims}] distance_metric=cosine" if quantized else f"FLOAT[{dims}]"
        db.execute(f"CREATE VIRTUAL TABLE chunks_vec USING vec0(id TEXT PRIMARY KEY, embedding {layout})")
        db.execute("INSERT INTO main.chunks_vec_chunks SELECT * FROM disk.chunks_vec_chunks")
        db.execute("INSERT INTO main.chunks_vec_rowids SELECT * FROM disk.chunks_vec_rowids")
        db.execute(
            """INSERT INTO main.chunks_vec_vector_chunks00(_rowid_,rowid,vectors)
               SELECT _rowid_,rowid,vectors FROM disk.chunks_vec_vector_chunks00"""
        )
        return dims if quantized else dims * 4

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
