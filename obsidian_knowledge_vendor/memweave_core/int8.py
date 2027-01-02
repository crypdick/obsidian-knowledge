"""Unit-vector storage shared by the vault writer, cache and nearest-neighbor reader."""

import json
import math
import re
import struct
from array import array

import aiosqlite


def pack(values):
    scale = max(map(abs, values), default=0) or 1
    return array("b", (round(127 * x / scale) for x in values)).tobytes()


def unpack(blob):
    if isinstance(blob, str):
        return json.loads(blob)
    values = array("b", blob)
    norm = math.hypot(*values) or 1
    return [x / norm for x in values]


async def compact(db: aiosqlite.Connection) -> bool:
    return bool(await db.execute_fetchall(
        "SELECT 1 FROM sqlite_master WHERE name='chunks_vec' AND sql LIKE '%INT8[%'"
    ))


async def migrate(db: aiosqlite.Connection) -> None:
    if await db.execute_fetchall("SELECT 1 FROM sqlite_master WHERE name='vault_int8'"):
        return
    await db.create_function("pack_json", 1, lambda text: pack(json.loads(text)))
    await db.create_function("pack_float", 1, lambda blob: pack(struct.unpack(f"<{len(blob)//4}f", blob)))
    await db.execute("SAVEPOINT convert_vectors")
    try:
        rows = await db.execute_fetchall("SELECT sql FROM sqlite_master WHERE name='chunks_vec'")
        if rows and (match := re.search(r"FLOAT\[(\d+)\]", rows[0][0], re.I)):
            size = int(match[1])
            await db.execute("CREATE TEMP TABLE converted AS SELECT id,pack_float(embedding) AS v FROM chunks_vec")
            await db.execute("DROP TABLE chunks_vec")
            await db.execute(
                f"CREATE VIRTUAL TABLE chunks_vec USING vec0(id TEXT PRIMARY KEY, embedding INT8[{size}] distance_metric=cosine)"
            )
            await db.execute("INSERT INTO chunks_vec(id,embedding) SELECT id,vec_int8(v) FROM converted")
            await db.execute("DROP TABLE converted")
        await db.execute("UPDATE chunks SET embedding=pack_json(embedding) WHERE typeof(embedding)='text'")
        await db.execute("UPDATE embedding_cache SET embedding=pack_json(embedding) WHERE typeof(embedding)='text'")
        await db.execute("CREATE TABLE vault_int8(version INTEGER)")
    except Exception:
        await db.execute("ROLLBACK TO convert_vectors")
        raise
    finally:
        await db.execute("RELEASE convert_vectors")
