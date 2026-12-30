"""Streamable HTTP adapter for existing vault operations."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import secrets
import sys
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from urllib.parse import quote

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource, ToolAnnotations
from pydantic import AnyUrl, BaseModel, Field
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp
from vault_preferences import load_preferences

from lib.vault_index.cli import positive_int, resolve_vault
from lib.vault_index.mcp_garden import register_garden_native_tools, register_garden_tools
from lib.vault_index.mcp_index import (
    IndexStatus,
    IndexUpdate,
    SearchObserver,
    observe_search,
    read_index_status,
    refresh_index,
    run_index_command,
)
from lib.vault_index.mcp_inspect import register_inspection_tools
from lib.vault_index.mcp_native import register_native_tools
from lib.vault_index.mcp_preview import register_preview_tools
from lib.vault_index.models import ManagedSearchHit, ManagedSearchReport, SearchMode, SearchReport
from lib.vault_index.native_vault import restricted_vault_path, run_vault_mutation
from lib.vault_index.search_budget import search_ttl_seconds
from lib.vault_index.templates import create_from_template, list_templates
from lib.vault_index.vault_files import (
    ExpectedDigest,
    VaultEdit,
    copy_vault_file,
    make_vault_directory,
    patch_vault_file,
    read_vault_file,
    write_vault_file,
)

# NOTE: docs/MCP.md documents this raw-byte ceiling and client handoff limits.
MAX_DOWNLOAD_BYTES = 6 * 1024 * 1024


class DownloadMetadata(BaseModel):
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str


class DoctorReport(BaseModel):
    passed: bool
    report: str


class ManagedWritePolicy(BaseModel):
    ai_managed: tuple[str, ...]
    ai_readonly_folders: tuple[str, ...]
    ai_readonly_root_files: tuple[str, ...]

    def check(self, relative: Path) -> None:
        if not any(relative.is_relative_to(zone) for zone in self.ai_managed):
            raise ValueError("outside managed vault zones")
        if relative.as_posix() in self.ai_readonly_root_files or any(
            relative.is_relative_to(folder) for folder in self.ai_readonly_folders
        ):
            raise ValueError("read-only vault path")


class BearerAuth(BaseHTTPMiddleware):
    """Optional private-server bearer authentication, independent of tunnel auth."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        super().__init__(app)
        self.authorization = f"Bearer {token}".encode()

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        supplied = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(supplied, self.authorization):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)


def managed_search_report(vault: Path, report: SearchReport) -> ManagedSearchReport:
    readable_hits = []
    for hit in report.hits:
        try:
            path = restricted_vault_path(vault, hit.path)
        except ValueError:
            continue
        readable_hits.append(ManagedSearchHit(path=path, score=hit.score, snippet=hit.snippet))
    return ManagedSearchReport(mode=report.mode, hits=readable_hits)


def _search_flags(
    top_k: int | None,
    all_paths: bool,
    path: str | None,
    similar: bool,
    mode: SearchMode | None,
    explain: bool,
) -> list[str]:
    command: list[str] = []
    if top_k is not None:
        command.extend(["--top-k", str(top_k)])
    if all_paths:
        command.append("--all")
    if path is not None:
        command.append(f"--path={path}")
    if similar:
        command.append("--similar")
    if mode is not None:
        command.append(f"--mode={mode}")
    if explain:
        command.append("--explain")
    return command


def _register_search_tools(server: FastMCP, vault: Path, observer: SearchObserver | None) -> None:
    # Search, memory lookup and live diagnostics share one query slot per server.
    from lib.vault_index.search_worker import SearchWorker

    worker = SearchWorker() if os.getenv("OBSIDIAN_KNOWLEDGE_WARM_SEARCH") == "1" else None
    search_lock = asyncio.Lock()

    @asynccontextmanager
    async def query_slot() -> AsyncIterator[None]:
        # NOTE: docs/MCP.md. Leave five seconds of the client's ten-second
        # margin for transport and cleanup, including under queue contention.
        try:
            async with asyncio.timeout(max(1, search_ttl_seconds()) + 5), search_lock:
                yield
        except TimeoutError as exc:
            raise ValueError("vault search timed out waiting for or running a query; retry") from exc

    async def vault_search(
        query: Annotated[str, Field(min_length=1)],
        top_k: Annotated[int | None, Field(gt=0)] = None,
        all_paths: bool = False,
        path: str | None = None,
        similar: bool = False,
        mode: SearchMode | None = None,
        explain: bool = False,
    ) -> SearchReport:
        """Search under path. Use mode=identifier for one exact key without related hits, or similar for a seed note path. explain adds timings and candidate limits. all_paths bypasses only the digest."""
        command = ["--vault", str(vault), "--json"]
        command.extend(_search_flags(top_k, all_paths, path, similar, mode, explain or observer is not None))
        command.extend(["--", query])
        requested = perf_counter()
        async with query_slot():
            acquired = perf_counter()
            if worker is None:
                prefix = [sys.executable, "-m", "lib.vault_index.cli", "--local", "search"]
                stdout, _ = await run_index_command(prefix + command, "search")
            else:
                stdout = await worker.search(command)
        finished = perf_counter()
        report = SearchReport.model_validate(json.loads(stdout))
        observe_search(report, observer, explain, requested, acquired, finished)
        return report

    server.add_tool(vault_search, annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_managed_search(
        query: Annotated[str, Field(min_length=1)],
        top_k: Annotated[int | None, Field(gt=0)] = None,
        all_paths: bool = False,
        path: str | None = None,
    ) -> ManagedSearchReport:
        """Search a vault-relative directory recursively, restricted to vault_managed_read paths."""
        report = await vault_search(query, top_k, all_paths, path)
        return managed_search_report(vault, report)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_remember(
        memory: Annotated[str, Field(min_length=1)],
        top_k: Annotated[int | None, Field(gt=0)] = None,
        all_paths: bool = False,
    ) -> SearchReport:
        """Suggest scored candidate homes for a memory without saving it."""
        return await vault_search(memory, top_k, all_paths)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_search_doctor(
        queries: list[str] | None = None,
        top_k: Annotated[int, Field(gt=0)] = 3,
        digest_only: bool = False,
    ) -> DoctorReport:
        """Run live known-hit searches without exposing host filesystem locations."""
        command = [
            sys.executable,
            "-m",
            "lib.vault_index.cli",
            "--local",
            "doctor",
            "--vault",
            str(vault),
            "--top-k",
            str(top_k),
            "--no-host-paths",
        ]
        command.extend(f"--query={query}" for query in queries or ())
        if digest_only:
            command.append("--digest-only")
        async with query_slot():
            stdout, stderr = await run_index_command(command, "search doctor", accepted_exit_codes=(0, 2))
        if not stdout:
            raise ValueError(stderr.decode(errors="replace").strip() or "vault search doctor failed")
        report = stdout.decode().rstrip()
        return DoctorReport(passed=report.endswith("\nstatus: PASS"), report=report)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_search_status() -> IndexStatus:
        """Check readiness, watcher presence, last scan age and queue lag without rebuilding."""
        return await asyncio.to_thread(read_index_status, vault)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    async def vault_search_update(force: bool = False, paths: list[str] | None = None) -> IndexUpdate:
        """Queue reconciliation, a forced rebuild, or selected paths for the indexing worker."""
        from lib.vault_index.index_worker import queue_index_update

        await asyncio.to_thread(queue_index_update, vault, force=force, paths=paths)
        return IndexUpdate(status="queued")


def create_server(
    vault: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    allowed_hosts: list[str] | None = None,
    search_observer: SearchObserver | None = None,
) -> FastMCP:
    """Create a server bound to one existing vault; clients cannot select roots."""
    vault = vault.expanduser().resolve(strict=True)
    if not vault.is_dir():
        raise ValueError("vault must be a directory")

    # NOTE: docs/MCP.md documents transport defaults and tool contracts.
    server = FastMCP(
        "obsidian-knowledge",
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", f"{host}:*", *(allowed_hosts or [])],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", f"http://{host}:*"],
        ),
    )
    file_lock = threading.Lock()

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    async def vault_papercut(description: str, repository: str = "") -> dict[str, str]:
        """Append workflow friction to an owner/repo log or the global log."""
        from lib.vault_index.papercuts import record_papercut

        record = await asyncio.to_thread(
            run_vault_mutation,
            file_lock,
            partial(record_papercut, vault, description, cwd=vault, repository=repository),
        )
        return {"path": record.path.relative_to(vault).as_posix(), "status": "logged"}

    async def vault_read(path: str) -> str:
        """Read UTF-8 text from a vault-relative file. Paths cannot escape the vault."""
        content = await asyncio.to_thread(read_vault_file, vault, Path(path))
        return content.decode("utf-8")

    async def vault_write(
        path: str,
        content: str,
        replace: bool = False,
        encoding: Literal["utf-8", "base64"] = "utf-8",
        expected_sha256: ExpectedDigest | None = None,
    ) -> dict[str, str]:
        """Write UTF-8 text or base64-encoded bytes atomically; existing files require replace=true.

        Pass content="" to create a blank UTF-8 Markdown note with replace=false.
        """
        data = base64.b64decode(content, validate=True) if encoding == "base64" else content.encode("utf-8")
        target = await asyncio.to_thread(
            run_vault_mutation,
            file_lock,
            partial(
                write_vault_file,
                vault,
                Path(path),
                data,
                replace=replace,
                allow_blank_note=encoding == "utf-8",
                expected_sha256=expected_sha256,
            ),
        )
        return {
            "path": target.relative_to(vault).as_posix(),
            "status": "wrote and verified",
            "index": await refresh_index(vault, [target.relative_to(vault).as_posix()]),
        }

    server.add_tool(vault_read, annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    server.add_tool(vault_write, annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))

    @server.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))
    async def vault_patch(
        path: str,
        old_str: Annotated[str, Field(min_length=1)] | None = None,
        new_str: str | None = None,
        expected_sha256: ExpectedDigest | None = None,
        edits: list[VaultEdit] | None = None,
    ) -> dict[str, str]:
        """Replace unique literal matches in one write. Use old_str and new_str OR a list of edits."""
        target = await asyncio.to_thread(
            run_vault_mutation,
            file_lock,
            partial(
                patch_vault_file,
                vault,
                Path(path),
                old_str,
                new_str,
                expected_sha256=expected_sha256,
                edits=edits,
            ),
        )
        return {
            "path": target.relative_to(vault).as_posix(),
            "status": "patched and verified",
            "index": await refresh_index(vault, [target.relative_to(vault).as_posix()]),
        }

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_managed_read(path: str) -> str:
        """Read a visible, unprotected file without following symlinks."""
        return await vault_read(restricted_vault_path(vault, path))

    @server.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))
    async def vault_managed_write(path: str, content: str, replace: bool = False) -> dict[str, str]:
        """Write an unprotected Markdown file in the vault's configured managed zones."""
        relative = restricted_vault_path(vault, path)
        target = Path(relative)
        if target.suffix != ".md" or target.name in {"AGENTS.md", "CLAUDE.md"}:
            raise ValueError("managed writes require an unprotected Markdown path")
        preferences = load_preferences(vault / ".claude/obsidian-knowledge.yaml")
        ManagedWritePolicy.model_validate(preferences.root).check(target)
        return await vault_write(relative, content, replace)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    async def vault_copy(from_path: str, to_path: str) -> dict[str, str]:
        """Copy exact bytes between visible paths, never overwriting the destination."""
        target = await asyncio.to_thread(
            run_vault_mutation, file_lock, partial(copy_vault_file, vault, Path(from_path), Path(to_path))
        )
        relative = target.relative_to(vault).as_posix()
        return {
            "path": relative,
            "status": "copied and verified",
            "index": await refresh_index(vault, [relative]),
        }

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def vault_mkdir(path: str) -> dict[str, str]:
        """Ensure a visible directory and its parents exist."""
        target = await asyncio.to_thread(
            run_vault_mutation, file_lock, partial(make_vault_directory, vault, Path(path))
        )
        return {"path": target.relative_to(vault).as_posix(), "status": "directory ready"}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def vault_templates() -> dict[str, list[str]]:
        """List available names for vault_create_from_template."""
        return await asyncio.to_thread(list_templates, vault)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    async def vault_create_from_template(
        template: str,
        title: str | None = None,
        date: str | None = None,
        path: str | None = None,
    ) -> dict[str, str]:
        """Create only. Use a name from vault_templates, optional title, YYYY-MM-DD date or path override. Returns the final vault-relative path."""
        relative = await asyncio.to_thread(
            run_vault_mutation, file_lock, partial(create_from_template, vault, template, title, date, path)
        )
        return {"path": relative, "index": await refresh_index(vault, [relative])}

    register_inspection_tools(server, vault)
    register_preview_tools(server, vault, file_lock)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def download_file(path: str) -> Annotated[CallToolResult, DownloadMetadata]:
        """Deliver original file bytes as an embedded MCP resource, up to 6 MiB. Client handles saving."""
        relative_path = Path(path)
        content = await asyncio.to_thread(read_vault_file, vault, relative_path, max_bytes=MAX_DOWNLOAD_BYTES)
        mime_type = mimetypes.guess_type(relative_path.name)[0] or "application/octet-stream"
        metadata = DownloadMetadata(
            filename=relative_path.name,
            mime_type=mime_type,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )
        return CallToolResult(
            structuredContent=metadata.model_dump(),
            content=[
                EmbeddedResource(
                    type="resource",
                    resource=BlobResourceContents(
                        uri=AnyUrl(f"obsidian-vault:///{quote(relative_path.as_posix(), safe='/')}"),
                        mimeType=mime_type,
                        blob=base64.b64encode(content).decode("ascii"),
                    ),
                )
            ],
        )

    _register_search_tools(server, vault, search_observer)
    register_native_tools(server, vault, file_lock, partial(refresh_index, vault))
    register_garden_tools(server, vault, file_lock)
    register_garden_native_tools(server, vault, file_lock)
    return server


def create_http_app(
    vault: Path, *, host: str = "127.0.0.1", port: int = 8000, allowed_hosts: list[str] | None = None
) -> Starlette:
    """Create the query service; indexing belongs to the separate worker."""
    return create_server(vault, host=host, port=port, allowed_hosts=allowed_hosts).streamable_http_app()


def main() -> None:
    """Run the private HTTP listener."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=positive_int, default=8000)
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        help="Additional trusted Host header, e.g. vault-server:*",
    )
    args = parser.parse_args()
    if args.port > 65535:
        parser.error("port must be between 1 and 65535")
    app = create_http_app(
        resolve_vault(args.vault), host=args.host, port=args.port, allowed_hosts=args.allowed_host
    )
    token = os.environ.get("OBSIDIAN_KNOWLEDGE_MCP_TOKEN")
    if token:
        app.add_middleware(BearerAuth, token=token)
    uvicorn.run(app, host=args.host, port=args.port)
