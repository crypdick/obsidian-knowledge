"""Read indexing progress without scanning notes, creating a cache or taking a writer lock."""

import contextlib
import fcntl
import sqlite3
import time
from pathlib import Path

from pydantic import BaseModel

from lib.vault_index.cache_paths import default_cache_dir


class Freshness(BaseModel):
    worker_running: bool | None = None
    pending_paths: int | None = None
    oldest_pending_seconds: int | None = None
    last_scan_age_seconds: int | None = None
    warnings: list[str]


def worker_interval(root: Path) -> float | None:
    """Only the long-lived watcher records a scan interval under the ownership lock."""
    try:
        with (root / ".worker.lock").open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return float(lock.read() or 0) or None
    except FileNotFoundError:
        return None
    return None


def read_freshness(vault: Path) -> Freshness:
    root = default_cache_dir(vault)
    now = time.time()
    status = Freshness(warnings=[])
    try:
        interval = worker_interval(root)
        status.worker_running = interval is not None
        if not interval:
            status.warnings.append("No index worker running; search results may be stale")
        scan = root / "last-scan"
        if scan.exists():
            status.last_scan_age_seconds = max(0, int(now - scan.stat().st_mtime))
            if interval and status.last_scan_age_seconds > 2 * interval:
                status.warnings.append(f"Last successful index scan was {status.last_scan_age_seconds}s ago")
        else:
            status.warnings.append("No successful index scan recorded")
        database = root / "pending.sqlite"
        if database.is_file():
            with contextlib.closing(
                sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            ) as db:
                count, oldest = db.execute(
                    "SELECT count(*), min(first_seen) FROM pending WHERE done < revision "
                    "AND path NOT IN ('@scan', '@rebuild')"
                ).fetchone()
            status.pending_paths = count
            if oldest is not None:
                status.oldest_pending_seconds = max(0, int(now - oldest))
                status.warnings.append(f"Index lag: {count} pending path(s); see search-status for age")
        else:
            status.warnings.append("No index queue found")
    except (OSError, ValueError, sqlite3.Error):
        status.warnings.append("Index freshness unavailable")
    return status
