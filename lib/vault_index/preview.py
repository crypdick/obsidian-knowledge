"""Run a fixed reading-view inspection for operator-reviewed app content only."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from lib.vault_index.native_vault import restricted_vault_path
from lib.vault_index.obsidian_cli import NativeObsidian
from lib.vault_index.vault_files import ExpectedDigest


class PreviewAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["inspect", "click", "input"]
    selector: str = Field(min_length=1, max_length=128)
    value: str = Field(default="", max_length=256)


class PreviewRequest(BaseModel):
    path: str
    widget: str | None
    width: int = Field(ge=320, le=1600)
    actions: list[PreviewAction] = Field(max_length=12)


async def preview(
    vault: Path, path: str, widget: str | None, width: int, actions: list[dict[str, str]] | None
) -> dict[str, Any]:
    approved = TypeAdapter(dict[str, ExpectedDigest]).validate_json(
        os.environ.get("OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES", "{}")
    )
    path = restricted_vault_path(vault, path)
    if widget is not None:
        widget = restricted_vault_path(vault, widget)
    if not path.endswith(".md") or (widget is not None and not widget.lower().endswith((".html", ".htm"))):
        raise ValueError("preview requires a Markdown note and optional HTML widget")
    if path not in approved or (widget is not None and widget not in approved):
        raise ValueError("native preview requires server-approved note and widget hashes")
    request = PreviewRequest.model_validate(
        {"path": path, "widget": widget, "width": width, "actions": actions or []}
    )
    # Restrict approved dependencies too: an embed may resolve to a protected or symlinked file.
    checked = {restricted_vault_path(vault, name): digest for name, digest in approved.items()}
    payload = json.dumps([request.model_dump(), checked], ensure_ascii=True)
    script = Path(__file__).with_suffix(".js").read_text()
    code = f"({script})(...JSON.parse({json.dumps(payload)}))"
    result = await NativeObsidian(vault).run_json("eval", f"code={code}", "raw")
    if not isinstance(result, dict) or not result.get("screenshot"):
        raise ValueError("native preview returned no image")
    return result
