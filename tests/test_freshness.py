"""Worker presence and queue lag are independent of persisted vector readiness."""

import fcntl
import os
import time

from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.dirty_paths import DirtyPaths
from lib.vault_index.freshness import read_freshness
from lib.vault_index.index_worker import worker_running
from lib.vault_index.mcp_index import read_index_status


def test_lag_and_live_owner(tmp_path):
    cache = default_cache_dir(tmp_path)
    pending = DirtyPaths(cache / "pending.sqlite")
    now = time.time()
    pending.mark("@scan", "old", now=now - 300)
    pending.mark("deleted.md", "deleted", now=now - 90)
    pending.mark("changed.md", "one", now=now - 50)
    pending.mark("changed.md", "two")
    stamp = cache / "last-scan"
    stamp.touch()
    with (cache / ".worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert not read_freshness(tmp_path).worker_running  # foreground sync
        lock.write("60")
        lock.flush()
        assert worker_running(tmp_path)
        status = read_index_status(tmp_path).freshness
        assert status.worker_running and status.pending_paths == 2
        assert 90 <= status.oldest_pending_seconds < 100
        assert status.last_scan_age_seconds < 10
        assert len(status.warnings) == 1 and "Index lag" in status.warnings[0]
        pending.complete("deleted.md", 1)
        pending.complete("changed.md", 2)
        assert not read_freshness(tmp_path).warnings
        os.utime(stamp, (now - 200, now - 200))
        assert "Last successful" in read_freshness(tmp_path).warnings[0]
    status = read_freshness(tmp_path)
    assert not status.worker_running and status.oldest_pending_seconds is None
    assert "No index worker" in status.warnings[0]


def test_unreadable_queue_is_not_fresh(tmp_path):
    cache = default_cache_dir(tmp_path)
    cache.mkdir(parents=True)
    (cache / "pending.sqlite").write_bytes(b"not a db")
    status = read_freshness(tmp_path)
    assert status.pending_paths is None and "Index freshness unavailable" in status.warnings
