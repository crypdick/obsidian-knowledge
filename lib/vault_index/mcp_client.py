"""Opt-in, single-vault CLI transport. Never retry a mutation against another backend."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, HttpUrl, model_validator
from vault_registry import registry_path

from lib.vault_index.papercuts import papercut_repository
from lib.vault_index.search_budget import search_ttl_seconds


class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    url: HttpUrl
    token_file: Path | None = None

    @model_validator(mode="after")
    def validate_endpoint(self) -> ClientConfig:
        if self.url.username or self.url.password or self.url.query or self.url.fragment:
            raise ValueError("MCP URL must not include credentials, query or fragment")
        if self.url.scheme != "https" and self.url.host not in {"localhost", "127.0.0.1", "[::1]"}:
            raise ValueError("non-loopback MCP requires HTTPS")
        return self

    def headers(self) -> dict[str, str]:
        if self.token_file is None:
            return {}
        token = self.token_file.expanduser().read_text().strip()
        if not token or not token.isascii() or not token.isprintable():
            raise ValueError("Invalid MCP token file")
        return {"Authorization": f"Bearer {token}"}


def client_config() -> ClientConfig | None:
    path = Path(os.environ.get("OBSIDIAN_KNOWLEDGE_CLIENT_CONFIG", registry_path().with_name("client.yaml")))
    try:
        raw = path.read_text()
    except FileNotFoundError:
        if path.is_symlink() or "OBSIDIAN_KNOWLEDGE_CLIENT_CONFIG" in os.environ:
            raise ValueError("Broken MCP client configuration link") from None
        return None
    return ClientConfig.model_validate(yaml.safe_load(raw))


def tool_request(args: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    """Map parsed CLI arguments, never raw argv or a client-selected vault root."""
    cmd = args.cmd
    params = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in vars(args).items()
        if key
        not in {
            "cmd",
            "vault",
            "vault_operation",
            "json",
            "no_host_paths",
            "timeout_seconds",
            "all_pages",
            "paths_only",
            "null",
            "number",
        }
        and value is not None
    }
    if cmd in {"search", "remember"}:
        params["all_paths"] = params.pop("all")
    elif cmd == "doctor":
        cmd = "search_doctor"
    elif cmd == "read":
        return "download_file", params
    elif cmd == "write":
        params.update(encoding="base64", content=base64.b64encode(sys.stdin.buffer.read()).decode())
    elif cmd == "patch" and args.edits is not None:
        params["edits"] = [edit.model_dump() for edit in args.edits]
    elif cmd == "append":
        params["content"] = sys.stdin.buffer.read().decode("utf-8")
    elif cmd == "papercut":
        params.setdefault("repository", papercut_repository(Path.cwd()))
    elif cmd == "reindex":
        cmd = "search_update"
    return "vault_" + cmd.replace("-", "_"), params


async def invoke(config: ClientConfig, tool: str, params: dict[str, Any], seconds: int) -> dict[str, Any]:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    headers = config.headers()
    try:
        async with (
            asyncio.timeout(seconds),
            httpx.AsyncClient(headers=headers, timeout=seconds, trust_env=False) as http,
            streamable_http_client(str(config.url), http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            # Older servers may ignore unknown arguments, including stale-write guards.
            extensions = {
                "vault_search": {"path", "similar", "mode", "explain"},
                "vault_write": {"expected_sha256"},
                "vault_patch": {"edits"},
                "vault_list": {"entry_type", "include", "exclude"},
            }.get(tool, set()).intersection(params)
            missing: set[str] = set()
            if extensions:
                available = await session.list_tools()
                properties: dict[str, Any] = next(
                    (item.inputSchema.get("properties", {}) for item in available.tools if item.name == tool),
                    {},
                )
                missing = extensions.difference(properties)
            # Raise only after clean shutdown: SDK task groups wrap in-session errors.
            reply = None if missing else await session.call_tool(tool, params)
    except (ExceptionGroup, httpx.HTTPError, TimeoutError) as exc:
        raise ValueError(
            f"MCP {tool} request failed; check endpoint and authentication. No local fallback."
        ) from exc
    if reply is None:
        raise ValueError(f"MCP {tool} does not advertise {', '.join(sorted(missing))}; upgrade server")
    if reply.isError:
        raise ValueError(
            f"MCP {tool}: " + " ".join(part.text for part in reply.content if part.type == "text")
        )
    if reply.structuredContent is None:
        raise ValueError(f"Missing structured response from {tool}")
    result = reply.structuredContent
    if tool in {"vault_preview", "vault_widget_test"}:
        from mcp.types import ImageContent

        image = next((part for part in reply.content if isinstance(part, ImageContent)), None)
        if image is None or image.mimeType != "image/png":
            raise ValueError("Missing preview PNG")
        result["screenshot"] = image.data
    if tool == "download_file":
        from mcp.types import BlobResourceContents, EmbeddedResource

        part = next((item for item in reply.content if isinstance(item, EmbeddedResource)), None)
        if not part or not isinstance(part.resource, BlobResourceContents):
            raise ValueError("Missing MCP file content")
        data = base64.b64decode(part.resource.blob, validate=True)
        if hashlib.sha256(data).hexdigest() != result.get("sha256"):
            raise ValueError("MCP download checksum mismatch")
        sys.stdout.buffer.write(data)
    return result


def call(config: ClientConfig, args: argparse.Namespace) -> dict[str, Any]:
    tool, params = tool_request(args)
    timeout = max(1, search_ttl_seconds()) + 10
    if tool == "vault_garden_audit":
        timeout = 250
    elif args.cmd == "reindex" and args.timeout_seconds:
        timeout = max(1, args.timeout_seconds)
    return asyncio.run(invoke(config, tool, params, timeout))


def render(args: argparse.Namespace, result: dict[str, Any]) -> int:
    if args.cmd == "doctor":
        sys.stdout.write(result["report"] + "\n")
        return 0 if result["passed"] else 2
    if args.cmd == "read-text" and args.number:
        from lib.vault_index.cli_vault import render_numbered

        return render_numbered(result)
    if args.cmd.startswith("garden_") and "exit_code" in result:
        sys.stdout.write(result["stdout"])
        sys.stderr.write(result["stderr"])
        return int(result["exit_code"])
    if args.cmd == "create-from-template":
        sys.stdout.write(result["path"] + "\n")
    elif args.cmd == "write":
        sys.stdout.write(f"Wrote and verified: {result['path']}\n")
        if result["index"] != "queued":
            sys.stderr.write(f"index: {result['index']}\n")
    elif args.cmd == "papercut":
        sys.stdout.write(f"Logged papercut: {result['path']}\n")
    elif args.cmd == "reindex":
        sys.stdout.write("Queued index update\n")
    elif args.cmd != "read":
        sys.stdout.write(json.dumps(result) + "\n")
    return 0
