"""Synchronous adapter for one SQLite database per trusted collection."""

from __future__ import annotations

import json
import math
import sqlite3
import struct
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from . import vectors
from .primitives import RawSearchRow, bm25_rank_to_score, build_fts_query, make_provider_key
from .ranking import fuse
from .telemetry import Observer, observe


@dataclass(frozen=True)
class Record:
    id: str
    scope: str
    text: str


@dataclass(frozen=True)
class Hit(Record):
    score: float
    explain: dict[str, str | float | int | None]


class Provider(Protocol):
    @property
    def fingerprint(self) -> str: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class Ollama:
    base_url: str
    model: str = "bge-m3"
    timeout: float = 120

    @property
    def fingerprint(self) -> str:
        return make_provider_key("ollama", self.model, self.base_url.rstrip("/"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        response = httpx.post(
            self.base_url.rstrip("/") + "/api/embed",
            json={"model": self.model, "input": texts, "truncate": False},
            timeout=self.timeout,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()["embeddings"]


_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS retrieval_metadata(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), fingerprint TEXT NOT NULL, dims INTEGER
);
CREATE TABLE IF NOT EXISTS chunks(
    rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, path TEXT NOT NULL, source TEXT NOT NULL,
    start_line INTEGER DEFAULT 1, end_line INTEGER DEFAULT 1, text TEXT NOT NULL, model TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_model_source_id ON chunks(model,source,id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text,content='chunks',content_rowid='rowid');
CREATE TRIGGER IF NOT EXISTS fts_insert AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid,text) VALUES(new.rowid,new.text);
END;
CREATE TRIGGER IF NOT EXISTS fts_delete AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts,rowid,text) VALUES('delete',old.rowid,old.text);
END;
"""


def _pack(vector: list[float]) -> bytes:
    norm = math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        raise ValueError("invalid embedding")
    return struct.pack(f"<{len(vector)}f", *(v / norm for v in vector))


def _drop(db: sqlite3.Connection, ids: Iterable[str]) -> None:
    for key in ids:
        db.execute("DELETE FROM chunks_vec WHERE id=?", (key,))
        db.execute("DELETE FROM chunks WHERE id=?", (key,))


def _shortlist(
    db: sqlite3.Connection, blob: bytes, pool: int, model: str, scope: str | None
) -> str | None:
    if pool >= vectors.MAX_CANDIDATES:
        return None
    try:
        if not db.execute(vectors.READY).fetchone() or db.execute(vectors.PENDING).fetchone():
            return None
        sql, params, limit = vectors.shortlist_query(blob, pool, model, scope, "")
        ids = [row[0] for row in db.execute(sql, params)]
    except sqlite3.Error as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            raise
        return None
    return json.dumps(ids) if len(ids) == limit else None


class Index:
    """Use a distinct application-controlled path for each tenant. IDs are database-wide."""

    def __init__(
        self,
        path: Path,
        provider: Provider,
        observer: Observer | None = None,
        *,
        exact: bool = False,
        readonly: bool = False,
    ):
        self.path = Path(path).absolute()
        self.provider = provider
        self.observer = observer
        self.exact = exact
        self.readonly = readonly
        self.model = provider.fingerprint
        if readonly:
            with self._open() as db:
                self._dims(db)
            return
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            # Don't accidentally initialize a legacy or other application's SQLite database.
            if (
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
                and not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='retrieval_metadata'"
                ).fetchone()
            ):
                raise ValueError("not a record index")
            db.executescript(_SCHEMA)
            db.execute("INSERT OR IGNORE INTO retrieval_metadata VALUES(1,?,NULL)", (self.model,))
            self._dims(db)

    def _dims(self, db: sqlite3.Connection) -> int | None:
        identity, dims = db.execute(
            "SELECT fingerprint,dims FROM retrieval_metadata WHERE singleton=1"
        ).fetchone()
        if identity != self.model or self.provider.fingerprint != identity:
            raise ValueError("provider changed; build a new generation")
        return dims

    @contextmanager
    def _open(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        import sqlite_vec

        if write and self.readonly:
            raise PermissionError("read-only index")
        uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _embed(self, texts: list[str]) -> list[bytes]:
        with observe("embed", len(texts), self.observer):
            result = self.provider.embed(texts)
            if len(result) != len(texts) or len({len(v) for v in result}) != 1:
                raise ValueError("invalid embedding batch")
            return [_pack(vector) for vector in result]

    def upsert(self, records: Iterable[Record]) -> None:
        if self.readonly:
            raise PermissionError("read-only index")
        batch = list(records)
        if not batch:
            return
        with observe("upsert", len(batch), self.observer):
            if len({r.id for r in batch}) != len(batch) or any(
                not isinstance(value, str) or not value or "\0" in value
                for r in batch
                for value in (r.id, r.scope, r.text)
            ):
                raise ValueError("expected unique IDs and nonempty strings")
            # Reuse unchanged vectors even after a worker restart. Never hold a write lock during inference.
            with self._open() as reader:
                dims = self._dims(reader)
                known = {}
                if dims:
                    for r in batch:
                        row = reader.execute(
                            """SELECT v.embedding FROM chunks c JOIN chunks_vec v ON v.id=c.id
                                              WHERE c.id=? AND c.text=?""",
                            (r.id, r.text),
                        ).fetchone()
                        if row:
                            known[r.text] = row[0]
            missing = list(dict.fromkeys(r.text for r in batch if r.text not in known))
            if missing:
                known.update(zip(missing, self._embed(missing), strict=True))
            size = len(next(iter(known.values()))) // 4
            with self._open(write=True) as db:
                if self._dims(db) is None:
                    db.execute(
                        f"CREATE VIRTUAL TABLE chunks_vec USING vec0(id TEXT PRIMARY KEY,embedding FLOAT[{size}])"
                    )
                    db.execute("UPDATE retrieval_metadata SET dims=?", (size,))
                if self._dims(db) != size or any(len(blob) != 4 * size for blob in known.values()):
                    raise ValueError("embedding dimensions changed")
                _drop(db, (r.id for r in batch))
                db.executemany(
                    "INSERT INTO chunks(id,path,source,text,model) VALUES(?,?,?,?,?)",
                    ((r.id, r.id, r.scope, r.text, self.model) for r in batch),
                )
                db.executemany(
                    "INSERT INTO chunks_vec(id,embedding) VALUES(?,?)",
                    ((r.id, known[r.text]) for r in batch),
                )
                db.commit()
                if not self.exact and size % 8 == 0:
                    with suppress(sqlite3.Error):
                        vectors.refresh(db)

    def delete(self, ids: Iterable[str]) -> None:
        keys = list(ids)
        with observe("delete", len(keys), self.observer), self._open(write=True) as db:
            if self._dims(db):
                _drop(db, keys)

    def count(self, scope: str | None = None) -> int:
        with self._open() as db:
            self._dims(db)
            return db.execute(
                "SELECT count(*) FROM chunks WHERE ? IS NULL OR source=?", (scope, scope)
            ).fetchone()[0]

    def search(self, query: str, *, scope: str | None = None, limit: int = 10) -> list[Hit]:
        if not 1 <= limit <= 4096 or (scope is not None and (not isinstance(scope, str) or not scope)):
            raise ValueError("invalid limit or scope")
        with observe("search", observer=self.observer) as measurement:
            with self._open() as db:
                available = (
                    self._dims(db)
                    and db.execute(
                        "SELECT 1 FROM chunks WHERE ? IS NULL OR source=? LIMIT 1", (scope, scope)
                    ).fetchone()
                )
            if not available:
                return []
            blob = self._embed([query])[0]
            with self._open() as db:
                self._dims(db)
                hits = self._read(db, blob, query, scope, limit)
            measurement.count = len(hits)
            return hits

    def similar(self, id: str, *, scope: str | None = None, limit: int = 10) -> list[Hit]:
        if not 1 <= limit <= 4095 or (scope is not None and (not isinstance(scope, str) or not scope)):
            raise ValueError("invalid limit or scope")
        with observe("search", observer=self.observer) as measurement, self._open() as db:
            if not self._dims(db):
                return []
            row = db.execute(
                """SELECT v.embedding FROM chunks c JOIN chunks_vec v ON v.id=c.id
                              WHERE c.id=? AND (? IS NULL OR c.source=?)""",
                (id, scope, scope),
            ).fetchone()
            if not row:
                return []
            hits = [h for h in self._read(db, row[0], None, scope, limit + 1) if h.id != id][:limit]
            measurement.count = len(hits)
            return hits

    def _read(
        self, db: sqlite3.Connection, blob: bytes, query: str | None, scope: str | None, limit: int
    ) -> list[Hit]:
        pool = min(4096, max(200, limit * 4))
        ids = None if self.exact else _shortlist(db, blob, pool, self.model, scope)
        sql, params = vectors.nearest(blob, pool, self.model, scope, "", ids)
        semantic = [RawSearchRow(*row, vector_score=row[-1]) for row in db.execute(sql, params)]
        lexical = []
        if query is not None and (terms := build_fts_query(query)):
            for key, source, text, rank in db.execute(
                """
                SELECT c.id,c.source,c.text,bm25(chunks_fts) AS score
                FROM chunks_fts JOIN chunks c ON c.rowid=chunks_fts.rowid
                WHERE chunks_fts MATCH ? AND (? IS NULL OR c.source=?)
                ORDER BY score LIMIT ?""",
                (terms, scope, scope, pool),
            ):
                score = bm25_rank_to_score(rank)
                lexical.append(RawSearchRow(key, key, source, 1, 1, text, score, text_score=score))
        ranking = fuse(semantic, lexical, vector_only=query is None)
        return [
            Hit(
                row.path,
                row.source,
                row.text,
                row.score,
                {
                    "accelerator": "ann" if ids is not None else "exact",
                    "vector_rank": ranking.vector_ranks.get(row.path),
                    "text_rank": ranking.text_ranks.get(row.path),
                    "vector_score": row.vector_score,
                    "text_score": row.text_score,
                },
            )
            for row in ranking.rows[:limit]
        ]
