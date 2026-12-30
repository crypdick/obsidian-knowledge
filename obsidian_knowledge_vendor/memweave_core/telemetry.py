"""Opt-in operation counters. Never accept arbitrary labels or payloads."""

import json
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

Observer = Callable[[dict[str, str | int | float]], None]


@dataclass
class Measurement:
    count: int = 0


def _emit(event: dict[str, str | int | float]) -> None:
    if os.getenv("MEMWEAVE_TELEMETRY") != "1":
        return
    line = json.dumps(event, separators=(",", ":")) + "\n"
    destination = os.getenv("MEMWEAVE_TELEMETRY_FILE")
    if destination is None:
        sys.stderr.write(line)
        return
    path = Path(destination)
    if not path.is_absolute():
        return
    if path.exists() and path.stat().st_size >= 2 * 1024 * 1024:
        path.replace(destination + ".1")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)


@contextmanager
def observe(operation: str, count: int = 0, observer: Observer | None = None) -> Iterator[Measurement]:
    started = perf_counter()
    outcome = Measurement(count)
    status = "error"
    try:
        yield outcome
        status = "ok"
    finally:
        if operation in ("search", "upsert", "delete", "embed") and type(outcome.count) is int:
            with suppress(Exception):
                (observer or _emit)(
                    {
                        "component": "memweave",
                        "operation": operation,
                        "status": status,
                        "duration_ms": round((perf_counter() - started) * 1000, 3),
                        "count": outcome.count,
                    }
                )
