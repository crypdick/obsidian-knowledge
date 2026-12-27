"""Send one visible HTML fragment, never a vault mount or app context, to an isolated renderer."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from lib.vault_index.native_vault import restricted_vault_path
from lib.vault_index.vault_files import open_visible_file

# NOTE: docs/widget-test.md describes the sandbox contract, budgets and worker errors.
_MAX_HTML = 256 * 1024
_MAX_RESPONSE = 4 * 1024 * 1024


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["click", "press", "fill", "input", "inspect"]
    selector: str = Field(min_length=1, max_length=256)
    value: str = Field(default="", max_length=512)


class WidgetRequest(BaseModel):
    theme: Literal["light", "dark"]
    width: int = Field(ge=240, le=1440)
    height: int = Field(ge=160, le=1024)
    actions: list[Action] = Field(max_length=12)


class WidgetResult(BaseModel):
    screenshot: str
    observations: list[dict[str, str]]
    console: list[str]
    text: str
    frame_height: int
    content_width: int


class WidgetError(BaseModel):
    error: Literal[
        "widget action failed",
        "widget frame unavailable",
        "widget screenshot exceeds 3 MiB",
        "widget test timed out",
    ]
    step: int | None = Field(default=None, ge=1, le=12)


_RESPONSE: TypeAdapter[WidgetResult | WidgetError] = TypeAdapter(WidgetResult | WidgetError)


def _render(socket: str, payload: dict[str, Any]) -> WidgetResult:
    transport = httpx.HTTPTransport(uds=socket, trust_env=False)
    body = bytearray()
    try:
        with (
            httpx.Client(transport=transport, trust_env=False, timeout=20) as client,
            client.stream("POST", "http://worker/test", json=payload) as response,
        ):
            if response.status_code == 429:
                raise ValueError("isolated widget renderer busy; retry shortly")
            if response.status_code == 504:
                raise ValueError("widget test timed out")
            response.raise_for_status()
            for chunk in response.iter_raw():
                if len(body) + len(chunk) > _MAX_RESPONSE:
                    raise ValueError("widget result exceeds 4 MiB")
                body.extend(chunk)
    except httpx.TimeoutException:
        raise ValueError("widget test timed out") from None
    except httpx.HTTPError:
        raise ValueError("isolated widget renderer unavailable; check service and Chromium sandbox") from None
    try:
        result = _RESPONSE.validate_json(body)
    except ValueError:
        raise ValueError("invalid widget renderer response") from None
    if isinstance(result, WidgetError):
        where = f" at step {result.step}" if result.step else ""
        raise ValueError(result.error + where)
    png = base64.b64decode(result.screenshot, validate=True)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("expected widget PNG screenshot")
    return result


def widget_test(
    vault: Path,
    path: str,
    theme: str = "light",
    width: int = 800,
    height: int = 600,
    actions: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Render synthetic Obsidian-style embedding; never run HTML in the vault process."""
    request = WidgetRequest.model_validate(
        {"theme": theme, "width": width, "height": height, "actions": actions or []}
    )
    target = vault / restricted_vault_path(vault, path)
    if target.suffix.lower() not in {".html", ".htm"}:
        raise ValueError("widget must name an HTML file")
    socket = os.environ.get("OBSIDIAN_KNOWLEDGE_WIDGET_SOCKET")
    if not socket:
        raise ValueError("isolated widget renderer unavailable; set OBSIDIAN_KNOWLEDGE_WIDGET_SOCKET")
    try:
        with open_visible_file(vault, target) as source:
            data = source.read(_MAX_HTML + 1)
    except OSError:
        raise ValueError("cannot read widget HTML") from None
    if len(data) > _MAX_HTML:
        raise ValueError("widget HTML exceeds 256 KiB")
    payload = request.model_dump()
    payload["html"] = data.decode("utf-8-sig")
    result = _render(socket, payload)
    return {"theme": theme, "width": width, "height": height, **result.model_dump()}
