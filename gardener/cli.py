"""Dispatch installed gardener commands without plugin-cache paths."""

from __future__ import annotations

import argparse
import json
import sys

import yaml


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="obsidian-knowledge garden")
    parser.add_argument("operation", choices=("audit", "links", "index", "questions", "frontmatter"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    return parser


def remote_args(argv: list[str]) -> argparse.Namespace:
    """Reuse local option validation; only send named tool parameters."""
    from gardener import audit, frontmatter, index, links, questions
    from gardener.io import REPORT_PATH

    command = build_parser().parse_args(argv)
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
        commands[args.operation](args.arguments)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
