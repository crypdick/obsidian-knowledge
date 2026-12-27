"""Expose bounded render reports and image content, never server screenshot paths."""

from __future__ import annotations

import asyncio
from _thread import LockType
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, ImageContent, ToolAnnotations

from lib.vault_index.native_vault import run_vault_mutation
from lib.vault_index.preview import preview
from lib.vault_index.widget_test import widget_test


def image_report(report: dict[str, Any]) -> CallToolResult:
    image = ImageContent(type="image", mimeType="image/png", data=report.pop("screenshot"))
    return CallToolResult(content=[image], structuredContent=report)


def register_preview_tools(server: FastMCP, vault: Path, file_lock: LockType) -> None:
    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def vault_widget_test(
        path: str,
        theme: str = "light",
        width: int = 800,
        height: int = 600,
        actions: list[dict[str, str]] | None = None,
    ) -> Annotated[CallToolResult, dict[str, Any]]:
        """Test a visible HTML widget in an isolated synthetic host; not Obsidian. Steps: action, selector, optional value (click/input/fill/press/inspect)."""
        return image_report(await asyncio.to_thread(widget_test, vault, path, theme, width, height, actions))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
    async def vault_preview(
        path: str,
        widget: str | None = None,
        width: int = 800,
        actions: list[dict[str, str]] | None = None,
    ) -> Annotated[CallToolResult, dict[str, Any]]:
        """Preview operator-approved Markdown in a temporary Obsidian tab. Optional embedded HTML widget path and steps (action=inspect/click/input, selector, optional value). Returns cropped PNG and renderer identity."""

        def inspect_note() -> dict[str, Any]:
            return asyncio.run(preview(vault, path, widget, width, actions))

        return image_report(await asyncio.to_thread(run_vault_mutation, file_lock, inspect_note))
