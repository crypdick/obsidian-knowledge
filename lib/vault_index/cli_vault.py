"""Local CLI adapters for shared vault operations."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from lib.vault_index.native_vault import NativeVault, NonemptyText, ResultLimit, visible_vault_path
from lib.vault_index.templates import create_from_template, list_templates
from lib.vault_index.vault_files import (
    ExpectedDigest,
    VaultEdit,
    append_vault_file,
    copy_vault_file,
    make_vault_directory,
    patch_vault_file,
)
from lib.vault_index.vault_inspect import read_vault_text, stat_vault_paths
from lib.vault_index.vault_listing import list_vault_files
from lib.vault_index.vault_rg import rg_vault_files


class LineRange(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        start, separator, end = values.partition(":")
        if not separator or not start.isdecimal() or (end and not end.isdecimal()):
            parser.error(f"{option_string} requires START:END or START:")
        namespace.start_line = int(start)
        namespace.end_line = int(end) if end else None


def add_vault_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = add_parser(name, help=help_text)
        parser.add_argument("--vault", type=Path, help="Vault root")
        parser.set_defaults(vault_operation=True)
        return parser

    patch = command("patch", "Apply one or more unique literal replacements in a vault file")
    patch.add_argument("path", type=Path)
    patch.add_argument("old_str", nargs="?", type=TypeAdapter(NonemptyText).validate_python)
    patch.add_argument("new_str", nargs="?")
    patch.add_argument("--edits-json", dest="edits", type=TypeAdapter(list[VaultEdit]).validate_json)
    patch.add_argument("--expected-sha256", type=TypeAdapter(ExpectedDigest).validate_python)

    append = command("append", "Append literal UTF-8 from stdin to an existing vault file")
    append.add_argument("path")
    append.add_argument("--inline", action="store_true", help="Do not prepend a newline")

    command("templates", "List available note templates")
    create = command("create-from-template", "Create a new note and print its final vault path")
    create.add_argument("template", help="Name from templates")
    create.add_argument("--title", help="Initial title and answer to the note title prompt")
    create.add_argument("--date", help="Calendar date in YYYY-MM-DD format (default: today)")
    create.add_argument("--path", help="Override the destination chosen by the template")

    copy = command("copy", "Copy a visible file byte for byte to a new path")
    copy.add_argument("from_path", type=Path)
    copy.add_argument("to_path", type=Path)
    command("mkdir", "Create a visible directory and its parents").add_argument("path", type=Path)

    probe = command("stat", "Inspect visible paths, optionally hashing files")
    probe.add_argument("paths", nargs="+")
    probe.add_argument("--sha256", action="store_true")

    read = command("read-text", "Read bounded UTF-8 windows from visible files")
    read.add_argument("paths", nargs="+")
    read.set_defaults(start_line=None, end_line=None)
    window = read.add_mutually_exclusive_group()
    window.add_argument("--lines", action=LineRange, metavar="START:END")
    window.add_argument("--tail", type=int)
    read.add_argument("--number", "-n", action="store_true", help="Render numbered text instead of JSON")

    rg = command("rg", "Search visible text files using regex or fixed strings, without the app or index")
    rg.add_argument("pattern")
    rg.add_argument("paths", nargs="*")
    rg.add_argument("-F", "--fixed-strings", action="store_true")
    rg.add_argument("-i", "--ignore-case", action="store_true")
    rg.add_argument("-g", "--glob", "--include", dest="include", action="append")
    rg.add_argument("--exclude", action="append")
    rg.add_argument("-C", "--context", type=int, default=0)
    modes = rg.add_mutually_exclusive_group()
    modes.add_argument("-l", "--files-with-matches", action="store_true")
    modes.add_argument("-c", "--count", action="store_true")
    rg.add_argument("--max-results", type=int, default=100)
    rg.add_argument("-m", "--max-per-file", type=int, default=100)

    listing = command("list", "List visible vault files and folders as a JSON page")
    listing.add_argument("path", type=Path, nargs="?", default=Path("."))
    listing.add_argument("--recursive", action="store_true")
    listing.add_argument("--depth", type=int, default=3)
    listing.add_argument("--pattern")
    listing.add_argument("--type", dest="entry_type", choices=["file", "directory"])
    listing.add_argument("--include", action="append")
    listing.add_argument("--exclude", action="append")
    listing.add_argument("--paths-only", action="store_true")
    listing.add_argument(
        "-0", "--null", action="store_true", help="Print NUL-terminated paths instead of JSON"
    )
    listing.add_argument(
        "--all-pages", action="store_true", help="Continue through all pages, emitting one result per page"
    )
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)

    command("search-status", "Report index readiness, worker status, last scan age and queue lag")
    update = command("search-update", "Queue index maintenance without waiting for the worker")
    selection = update.add_mutually_exclusive_group()
    selection.add_argument("--force", action="store_true", help="Queue a new index generation")
    selection.add_argument("--path", action="append", dest="paths", help="Queue this path; repeatable")

    frontmatter = command("frontmatter", "Read or merge note properties through Obsidian")
    frontmatter.add_argument("path")
    frontmatter.add_argument("--updates", type=TypeAdapter(dict[str, Any]).validate_json, metavar="JSON")

    result_limit = TypeAdapter(ResultLimit).validate_python
    recent = command("recent", "List recently modified notes through Obsidian")
    recent.add_argument("--n", type=result_limit, default=10)
    recent.add_argument("--path-filter", default="")

    grep = command("grep", "Search live note content for literal text through Obsidian")
    grep.add_argument("query", type=TypeAdapter(NonemptyText).validate_python)
    grep.add_argument("--path-filter", default="")
    grep.add_argument("--max-results", type=result_limit, default=20)

    command("info", "Report vault information through Obsidian")

    preview = command("preview", "Inspect an approved Markdown reading view and optional widget")
    preview.add_argument("--widget", help="Vault-relative path of embedded HTML")
    widget = command("widget-test", "Render an HTML file in the isolated widget worker")
    widget.add_argument("--theme", choices=["light", "dark"], default="light")
    widget.add_argument("--height", type=int, default=600)
    for render in (preview, widget):
        render.add_argument("path")
        render.add_argument("--width", type=int, default=800)
        render.add_argument("--actions", type=TypeAdapter(list[dict[str, str]]).validate_json, metavar="JSON")

    delete = command("delete", "Trash a vault file through Obsidian")
    delete.add_argument("path")

    move = command("move", "Move a vault file through Obsidian, respecting its link update settings")
    move.add_argument("from_path")
    move.add_argument("to_path")
    move.add_argument("--dry-run", action="store_true")


async def _native_command(args: argparse.Namespace, vault: Path) -> dict[str, Any]:
    from lib.vault_index.mcp_index import refresh_index

    native = NativeVault(vault, threading.Lock(), partial(refresh_index, vault))
    match args.cmd:
        case "frontmatter":
            return await native.frontmatter(args.path, args.updates)
        case "recent":
            return await native.recent(args.n, args.path_filter)
        case "grep":
            return await native.grep(args.query, args.path_filter, args.max_results)
        case "info":
            return await native.info()
        case "delete":
            return await native.delete(args.path)
        case "move":
            return await native.move(args.from_path, args.to_path, args.dry_run)
    raise AssertionError(f"unexpected native command: {args.cmd}")


def _file_edit(args: argparse.Namespace, vault: Path) -> dict[str, str]:
    from lib.vault_index.mcp_index import refresh_index

    if args.cmd == "patch":
        target = patch_vault_file(
            vault,
            args.path,
            args.old_str,
            args.new_str,
            expected_sha256=args.expected_sha256,
            edits=args.edits,
        )
        status = "patched and verified"
    elif args.cmd == "copy":
        target = copy_vault_file(vault, args.from_path, args.to_path)
        status = "copied and verified"
    else:
        path = visible_vault_path(vault, args.path)
        target = append_vault_file(
            vault, Path(path), sys.stdin.buffer.read().decode("utf-8"), inline=args.inline
        )
        status = "appended"
    path = target.relative_to(vault).as_posix()
    return {"path": path, "status": status, "index": asyncio.run(refresh_index(vault, [path]))}


def render_listing(args: argparse.Namespace, fetch: Callable[[], dict[str, Any]]) -> int:
    """Stream one or all pages for either backend without accumulating a vault in memory."""
    while True:
        page = fetch()
        if args.paths_only or args.null:
            for entry in page["entries"]:
                sys.stdout.write(entry["path"] + ("\0" if args.null else "\n"))
        else:
            sys.stdout.write(json.dumps(page) + "\n")
        offset = page["next_offset"]
        if not args.all_pages or offset is None:
            return 0
        if not isinstance(offset, int) or offset <= args.offset:
            raise ValueError("invalid listing continuation")
        args.offset = offset


def render_numbered(report: dict[str, Any]) -> int:
    status = 0
    for item in report["entries"]:
        path = item["path"]
        if item["error"]:
            sys.stderr.write(f"{path}: {item['error']}\n")
            status = 1
            continue
        text = item["text"].replace("\r\n", "\n")
        for number, line in enumerate(
            text.removesuffix("\n").split("\n") if text else [], item["start_line"] or 1
        ):
            sys.stdout.write(f"{path}:{number}:{line}\n")
        if item["next_line"] is not None:
            sys.stderr.write(f"{path}: more text at line {item['next_line']}\n")
    return status


def run_vault_command(args: argparse.Namespace, vault: Path) -> int:
    match args.cmd:
        case "templates":
            report = json.dumps(list_templates(vault))
        case "create-from-template":
            from lib.vault_index.mcp_index import refresh_index

            report = create_from_template(vault, args.template, args.title, args.date, args.path)
            asyncio.run(refresh_index(vault, [report]))
        case "patch" | "append" | "copy":
            report = json.dumps(_file_edit(args, vault))
        case "list":
            return render_listing(
                args,
                lambda: list_vault_files(
                    vault,
                    args.path,
                    recursive=args.recursive,
                    depth=args.depth,
                    pattern=args.pattern,
                    entry_type=args.entry_type,
                    include=args.include,
                    exclude=args.exclude,
                    limit=args.limit,
                    offset=args.offset,
                ).model_dump(),
            )
        case "preview":
            from lib.vault_index.preview import preview

            report = json.dumps(asyncio.run(preview(vault, args.path, args.widget, args.width, args.actions)))
        case "widget-test":
            from lib.vault_index.widget_test import widget_test

            report = json.dumps(
                widget_test(vault, args.path, args.theme, args.width, args.height, args.actions)
            )
        case "mkdir":
            target = make_vault_directory(vault, args.path)
            report = json.dumps({"path": target.relative_to(vault).as_posix(), "status": "directory ready"})
        case "stat":
            report = stat_vault_paths(vault, args.paths, sha256=args.sha256).model_dump_json()
        case "read-text":
            windows = read_vault_text(
                vault, args.paths, start_line=args.start_line, end_line=args.end_line, tail=args.tail
            )
            if args.number:
                return render_numbered(windows.model_dump())
            report = windows.model_dump_json()
        case "rg":
            report = rg_vault_files(
                vault,
                args.pattern,
                args.paths or None,
                fixed_strings=args.fixed_strings,
                ignore_case=args.ignore_case,
                include=args.include,
                exclude=args.exclude,
                context=args.context,
                files_with_matches=args.files_with_matches,
                count=args.count,
                max_results=args.max_results,
                max_per_file=args.max_per_file,
            ).model_dump_json()
        case "search-status":
            from lib.vault_index.mcp_index import read_index_status

            report = read_index_status(vault).model_dump_json()
        case "search-update":
            from lib.vault_index.index_worker import queue_index_update

            queue_index_update(vault, force=args.force, paths=args.paths)
            report = '{"status":"queued"}'
        case _:
            report = json.dumps(asyncio.run(_native_command(args, vault)))
    sys.stdout.write(report + "\n")
    return 0
