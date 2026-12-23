"""Dispatch installed gardener commands without plugin-cache paths."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import yaml

NATIVE_READS = ("unresolved", "orphans", "backlinks")


def _native_args(command: argparse.Namespace) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=f"obsidian-knowledge garden {command.operation}")
    parser.add_argument("--vault", type=Path)
    parser.set_defaults(cmd="garden_" + command.operation)
    if command.operation == "backlinks":
        parser.add_argument("path")
    elif command.operation == "unresolved":
        parser.add_argument("--offset", type=int, default=0)
        parser.add_argument("--limit", type=int, default=20, choices=range(1, 21), metavar="1..20")
        parser.add_argument("--link-contains", default="")
        parser.add_argument("--snapshot", default="")
    args = parser.parse_args(command.arguments)
    if getattr(args, "offset", 0) < 0:
        parser.error("offset must be nonnegative")
    return args


def _native_read(args: argparse.Namespace) -> int:
    from lib.vault_index.cli import resolve_vault
    from lib.vault_index.mcp_garden import GardenEvidence
    from lib.vault_index.obsidian_cli import NativeObsidian

    evidence = GardenEvidence(NativeObsidian(resolve_vault(args.vault)))
    if args.cmd == "garden_unresolved":
        result = asyncio.run(evidence.unresolved(args.offset, args.limit, args.link_contains, args.snapshot))
    elif args.cmd == "garden_backlinks":
        result = asyncio.run(evidence.backlinks(args.path))
    else:
        result = asyncio.run(evidence.orphans())
    print(json.dumps(result))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="obsidian-knowledge garden")
    parser.add_argument(
        "operation", choices=("audit", "links", "index", "questions", "frontmatter", *NATIVE_READS)
    )
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    return parser


def remote_args(argv: list[str]) -> argparse.Namespace:
    """Reuse local option validation; only send named tool parameters."""
    from gardener import audit, frontmatter, index, links, questions
    from gardener.io import REPORT_PATH

    command = build_parser().parse_args(argv)
    if command.operation in NATIVE_READS:
        return _native_args(command)
    modules = {
        "audit": audit,
        "links": links,
        "index": index,
        "questions": questions,
        "frontmatter": frontmatter,
    }
    args: argparse.Namespace = modules[command.operation].parse_args(command.arguments)
    if command.operation != "frontmatter":
        args.vault = args.vault_root
        del args.vault_root
    if command.operation == "links":
        args.output_format = args.format
        del args.format
        args.unresolved = json.load(sys.stdin)
    elif command.operation == "index":
        args.path = args.index_path
        del args.index_path
        args.review = json.load(sys.stdin)
    elif command.operation == "questions":
        if args.report not in (None, REPORT_PATH):
            raise ValueError(f"--report must target {REPORT_PATH}")
        args.report = bool(args.report)
    elif command.operation == "frontmatter":
        del args.apply
    args.cmd = "garden_" + command.operation
    return args


def main(argv: list[str] | None = None) -> int:
    from gardener import audit, frontmatter, index, links, questions

    parser = build_parser()
    args = parser.parse_args(argv)
    commands = {
        "audit": audit.main,
        "links": links.main,
        "index": index.main,
        "questions": questions.main,
        "frontmatter": frontmatter.main,
    }
    try:
        if args.operation in NATIVE_READS:
            return _native_read(_native_args(args))
        commands[args.operation](args.arguments)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
