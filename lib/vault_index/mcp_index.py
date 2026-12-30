"""MCP index health, CLI index commands, and their result parsing."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.freshness import Freshness, read_freshness
from lib.vault_index.index_generations import active_cache
from lib.vault_index.index_state import vector_issue
from lib.vault_index.models import SearchReport


class IndexStatus(BaseModel):
    freshness: Freshness
    index_exists: bool
    indexed_files: int | None
    vector_index_ready: bool = Field(
        description="Persisted vector index matches settings; endpoint not probed."
    )
    degraded_reason: str | None


class IndexUpdate(BaseModel):
    status: Literal["queued"]


def read_index_status(vault: Path) -> IndexStatus:
    """Inspect persisted metadata without constructing Indexer or creating a cache.

    Report queue observations, not a guarantee about live note contents. This does
    not walk the vault, probe the network, or trigger index repair.
    """
    freshness = read_freshness(vault)
    cache = active_cache(default_cache_dir(vault))
    database = cache / "index.sqlite" if cache is not None else None
    if database is None or not database.is_file():
        return IndexStatus(
            freshness=freshness,
            index_exists=False,
            indexed_files=None,
            vector_index_ready=False,
            degraded_reason="index absent",
        )
    try:
        with contextlib.closing(
            sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=1)
        ) as connection:
            row = connection.execute("SELECT count(*) FROM files").fetchone()
            indexed_files = int(row[0])
    except sqlite3.Error as exc:
        return IndexStatus(
            freshness=freshness,
            index_exists=True,
            indexed_files=None,
            vector_index_ready=False,
            degraded_reason=f"index unreadable: {exc}",
        )
    issue = vector_issue(database.parent)
    reasons = {
        "index not built yet": "index empty",
        "index rebuild incomplete": "vector index rebuild incomplete; update required",
        "vectors missing after keyword-only sync": "index built in keyword-only mode",
    }
    reason = reasons.get(issue, issue) if issue is not None else None
    if issue is not None and issue.startswith("embedder changed"):
        reason = "embedding settings changed; update required"
    return IndexStatus(
        freshness=freshness,
        index_exists=True,
        indexed_files=indexed_files,
        vector_index_ready=reason is None,
        degraded_reason=reason,
    )


async def run_index_command(
    command: list[str],
    operation: str,
    *,
    accepted_exit_codes: tuple[int, ...] = (0,),
) -> tuple[bytes, bytes]:
    """Run one CLI operation under the caller's deadline and reap its process on cancellation."""
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode not in accepted_exit_codes:
        raise ValueError(stderr.decode(errors="replace").strip() or f"vault {operation} failed")
    return stdout, stderr


async def refresh_index(vault: Path, rel_paths: list[str]) -> str:
    """Coalesce mutations for the worker; never embed inside a write request."""
    from lib.vault_index.index_worker import enqueue_paths

    try:
        await asyncio.to_thread(enqueue_paths, vault, rel_paths)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return f"deferred to next scan: {exc}"
    return "queued"


SearchObserver = Callable[[dict[str, float]], None]


def observe_search(
    report: SearchReport,
    observer: SearchObserver | None,
    explain: bool,
    requested: float,
    acquired: float,
    finished: float,
) -> None:
    """Separate queue and child overhead from the engine's own clock."""
    if observer is not None and report.diagnostics is not None:
        timings = report.diagnostics.timings_ms
        stages = {
            key: timings[key]
            for key in (
                "cache_fill",
                "cache_update",
                "cache_hit",
                "cache_disk",
                "embedding",
                "vector",
                "keyword",
                "name",
                "fusion",
                "filtering",
                "excerpts",
                "centroid",
                "deduplication",
            )
            if key in timings
        }
        stages["queue"] = (acquired - requested) * 1000
        engine = timings.get("total", 0.0)
        preparation = sum(value for key, value in stages.items() if key.startswith("cache_"))
        stages["process_overhead"] = max(0.0, (finished - acquired) * 1000 - engine - preparation)
        stages["fallback" if report.degraded_reason else report.mode + "_total"] = engine
        with contextlib.suppress(Exception):
            observer(stages)
        if not explain:
            report.diagnostics = None
