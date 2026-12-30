"""Private pipe transport for the MCP server's one serialized search slot."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from typing import BinaryIO

from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.cli import build_parser, run_retrieval_command, search_ttl
from lib.vault_index.index_generations import active_cache
from lib.vault_index.search_budget import command_deadline, search_ttl_seconds
from lib.vault_index.vector_mirror import MIRROR, VectorMirror

IDLE_SECONDS = 30 * 60


class SearchWorker:
    """Server-owned child; the caller holds the query lock through cancellation."""

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.timer: asyncio.TimerHandle | None = None

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
        if self.process is not None:
            with suppress(ProcessLookupError):
                self.process.kill()
            self.process = None

    async def search(self, arguments: list[str]) -> bytes:
        if self.timer is not None:
            self.timer.cancel()
        if self.process is None or self.process.returncode is not None:
            self.process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "lib.vault_index.search_worker",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        child = self.process
        assert child.stdin is not None and child.stdout is not None
        try:
            child.stdin.write(json.dumps(arguments).encode() + b"\n")
            await child.stdin.drain()
            header = await child.stdout.readexactly(4)
            payload = await child.stdout.readexactly(int.from_bytes(header, "big"))
        except (asyncio.CancelledError, OSError, asyncio.IncompleteReadError) as exc:
            self.stop()
            await child.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ValueError("search worker exited; retry") from exc
        self.timer = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.stop)
        if payload.startswith(b"!"):
            raise ValueError(payload[1:].decode())
        return payload


def serve(source: BinaryIO, output: BinaryIO) -> None:
    parser = build_parser()
    mirror = VectorMirror()
    token = MIRROR.set(mirror)
    try:
        for line in source:
            args = parser.parse_args(["--local", "search", *json.loads(line)])
            text = io.StringIO()
            ttl = search_ttl_seconds()
            try:
                with (
                    redirect_stdout(text),
                    redirect_stderr(io.StringIO()),
                    search_ttl(ttl),
                    command_deadline(ttl),
                ):
                    if args.mode not in ("keyword", "identifier"):
                        cache = active_cache(default_cache_dir(Path(args.vault)))
                        if cache is not None:
                            mirror.prepare(cache / "index.sqlite")
                    run_retrieval_command(args)
                payload = text.getvalue().encode()
            except (ValueError, OSError) as exc:
                payload = ("!" + str(exc)).encode()
            output.write(len(payload).to_bytes(4, "big") + payload)
            output.flush()
    finally:
        MIRROR.reset(token)
        mirror.close()


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
