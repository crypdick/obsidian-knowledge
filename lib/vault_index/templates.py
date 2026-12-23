"""Discover note templates, render offline, and publish one verified Markdown file."""

from __future__ import annotations

import re
import subprocess
import sys
from datetime import date as CalendarDate
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field
from vault_preferences import load_preferences

from lib.vault_index.vault_files import open_visible_file, visible_vault_path, write_vault_file
from lib.vault_index.vault_listing import visible_entries


class TemplateSettings(BaseModel):
    folder: str = "Templates"
    timezone: str | None = None
    names: dict[str, str] | None = None
    paths: dict[str, str] = Field(default_factory=dict)


class Catalog(BaseModel):
    settings: TemplateSettings
    files: dict[str, Path]
    names: dict[str, str]

    def read(self, vault: Path, name: str) -> str:
        if name not in self.files:
            raise ValueError(f"missing template resource: {name}")
        with open_visible_file(vault, self.files[name]) as stream:
            data = stream.read(1_048_577)
        if len(data) > 1_048_576:
            raise ValueError("template resource exceeds 1 MiB")
        return data.decode("utf-8-sig")


class RenderRequest(BaseModel):
    source: str
    now: str
    path: str
    title: str | None
    scripts: dict[str, str] = Field(default_factory=dict)
    includes: dict[str, str] = Field(default_factory=dict)


class RenderedNote(BaseModel):
    path: str
    content: str


def _catalog(vault: Path) -> Catalog:
    settings = TemplateSettings.model_validate(load_preferences().root.get("note_templates", {}))
    folder = vault / visible_vault_path(vault, settings.folder)
    files: dict[str, Path] = {}
    if folder.is_dir():
        for entry in visible_entries(folder, vault, None):
            if not entry.is_directory and entry.path.endswith((".md", ".js")):
                file = vault / entry.path
                files[file.relative_to(folder).as_posix()] = file
    notes = {file[:-3]: file for file in files if file.endswith(".md")}
    names = notes
    if settings.names is not None:
        names = {
            alias: notes[stem]
            for alias, name in settings.names.items()
            if (stem := name.removesuffix(".md")) in notes
        }
    return Catalog(settings=settings, files=files, names=names)


def list_templates(vault: Path) -> dict[str, list[str]]:
    return {"templates": list(_catalog(vault).names)}


def _clock(settings: TemplateSettings, date: str | None) -> str:
    try:
        now = datetime.now(ZoneInfo(settings.timezone)) if settings.timezone else datetime.now().astimezone()
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown template timezone: {settings.timezone}") from exc
    day = now.date() if date is None else CalendarDate.fromisoformat(date)
    if date is not None and date != day.isoformat():
        raise ValueError("date must be YYYY-MM-DD")
    return datetime.combine(day, now.time()).isoformat(timespec="seconds")


def _render(request: RenderRequest) -> RenderedNote:
    worker = Path(__file__).with_name("template_worker.py")
    try:
        process = subprocess.run(
            [sys.executable, "-I", str(worker)],
            input=request.model_dump_json(),
            text=True,
            capture_output=True,
            timeout=3,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("template timed out") from exc
    if process.returncode:
        raise ValueError(f"template rendering failed: {process.stderr.strip()}")
    return RenderedNote.model_validate_json(process.stdout)


def _note_path(vault: Path, name: str) -> str:
    if not name.strip() or name.endswith("/") or any(c in name for c in "\r\n\\"):
        raise ValueError("invalid note path")
    return visible_vault_path(vault, name.removesuffix(".md") + ".md")


def create_from_template(
    vault: Path,
    template: str,
    title: str | None = None,
    date: str | None = None,
    path: str | None = None,
) -> str:
    catalog = _catalog(vault)
    if template not in catalog.names:
        raise ValueError(f"unknown note template: {template}; see templates")
    if title is not None and ("/" in title or not title.strip()):
        raise ValueError("title must be a nonempty filename, not a path")
    if path is None and template in catalog.settings.paths:
        if not title:
            raise ValueError("supply a title for this template")
        path = catalog.settings.paths[template].replace("{{title}}", title.removesuffix(".md"))
    source = catalog.read(vault, catalog.names[template])
    request = RenderRequest(
        source=source,
        now=_clock(catalog.settings, date),
        title=title,
        path=_note_path(vault, title or path or "Untitled"),
    )
    for script in set(re.findall(r"\btp\.user\.(\w+)", source)):
        request.scripts[script] = catalog.read(vault, f"Scripts/{script}.js")
    for link, stem in set(re.findall(r"""tp\.file\.include\(["'](\[\[([^]]+)\]\])["']\)""", source)):
        matches = [file for file in catalog.files if Path(file).name == stem + ".md"]
        if len(matches) != 1:
            raise ValueError(f"expected one template include: {link}")
        request.includes[link] = catalog.read(vault, matches[0])
    rendered = _render(request)
    if not (path or title) and "Untitled" in rendered.path:
        raise ValueError("supply a title or path for this template")
    target = _note_path(vault, rendered.path if path is None else path)
    if (vault / target).exists():
        raise FileExistsError(f"note already exists: {target}")
    write_vault_file(vault, Path(target), rendered.content.encode())
    return target
