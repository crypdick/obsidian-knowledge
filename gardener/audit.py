"""Audit managed-zone structure and vault-wide Markdown conventions."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from markdown_spans import markdown_text
from note_frontmatter import frontmatter_envelope

from gardener.conventions import sweep
from gardener.frontmatter import stacked_marker
from gardener.io import OrganizerPolicy, iter_markdown, iter_paths, resolve_vault, visible_path
from gardener.link_targets import resolve_target

SKIP_NAMES = {"index.md"}
SKIP_PATTERNS = [
    re.compile(r"^TODO-", re.IGNORECASE),
    re.compile(r"^CLAUDE", re.IGNORECASE),
]
TYPED_SUBFOLDERS = {"memory", "plans", "convos", "diary", "reference", "_sources", "archive"}
DUMPING_GROUND_SKIP_NAMES = {"archive", "_sources", "Utility"}
DUMPING_GROUND_THRESHOLD = 4
AUDIT_SKIP_ZONES = {"Utility"}

# Patterns matching filenames that belong in a typed subfolder (diary/, convos/,
# plans/) rather than at folder root. Inline files NOT matching these are
# treated as wiki/guide notes — convention says those stay at root and should
# not count toward the dumping-ground threshold.
MISPLACED_INLINE_PATTERNS = [
    re.compile(r"^\d{4}-\d{1,2}-\d{1,2}"),  # date-prefixed: diary/log
    re.compile(r"-design\.md$", re.IGNORECASE),  # design doc / plan
    re.compile(r"-convo\.md$", re.IGNORECASE),  # convo note
    re.compile(r"-diary\.md$", re.IGNORECASE),  # diary note
]


def is_skipped(name: str) -> bool:
    if name in SKIP_NAMES:
        return True
    return any(p.match(name) for p in SKIP_PATTERNS)


def extract_wikilink_targets(text: str) -> set[str]:
    return set(re.findall(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]", markdown_text(text)))


def index_has_body(path: Path) -> bool:
    """Count even a short redirect. Never infer emptiness from an unreadable map."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        envelope = frontmatter_envelope(text)
    except (OSError, ValueError):
        return True
    body = text[envelope.end() :] if envelope else text
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    return any(line.strip() and not re.match(r"^#{1,6}(?:\s|$)", line.strip()) for line in body.splitlines())


def has_visible_content(folder: Path, vault_root: Path) -> bool:
    return any(
        path.is_file() and (path.name != "index.md" or index_has_body(path))
        for path in iter_paths(vault_root, folder.relative_to(vault_root).as_posix())
    )


def linked_entries(targets: set[str], folder: Path, vault_root: Path) -> set[Path]:
    # NOTE: docs/CLI.md, Vault maintenance, describes conservative path resolution.
    entries = set()
    for target in targets:
        try:
            candidate = resolve_target(vault_root, folder, target)
        except ValueError:
            continue
        if candidate is not None:
            entries.add(candidate)
    return entries


def audit_folder(folder: Path, vault_root: Path, *, index_coverage: bool = False) -> list[str]:
    issues: list[str] = []

    if not has_visible_content(folder, vault_root):
        return [f"EMPTY_FOLDER\t{folder}"]

    children = []
    for child in folder.iterdir():
        try:
            visible_path(vault_root, child.relative_to(vault_root).as_posix())
        except ValueError:
            continue
        children.append(child)
    children_dirs = [d for d in children if d.is_dir() and has_visible_content(d, vault_root)]
    children_md = [f for f in children if f.is_file() and f.suffix == ".md"]

    if index_coverage and folder.name != "memory":
        issues.extend(check_index(folder, vault_root, children_dirs, children_md))

    has_subfolders = len(children_dirs) > 0
    if has_subfolders and folder.name not in DUMPING_GROUND_SKIP_NAMES | TYPED_SUBFOLDERS:
        inline_files = [f for f in children_md if not is_skipped(f.name) and f.name.lower() != "index.md"]
        misplaced = [f for f in inline_files if is_misplaced_inline(f.name)]
        if len(misplaced) >= DUMPING_GROUND_THRESHOLD:
            issues.append(
                f"DUMPING_GROUND\t{folder}\t"
                f"misplaced={len(misplaced)}\tinline_total={len(inline_files)}\t"
                f"subfolders={len(children_dirs)}"
            )

    return issues


def check_index(
    folder: Path, vault_root: Path, children_dirs: list[Path], children_md: list[Path]
) -> list[str]:
    issues: list[str] = []
    index = folder / "index.md"

    if index not in children_md:
        issues.append(f"MISSING_INDEX\t{folder}")
        return issues

    index_text = index.read_text(encoding="utf-8", errors="replace")
    linked = linked_entries(extract_wikilink_targets(index_text), folder, vault_root)

    for md in children_md:
        if is_skipped(md.name):
            continue
        if md not in linked:
            issues.append(f"NOT_INDEXED\t{index}\tentry={md.name}")

    for d in children_dirs:
        if d.name != "memory" and d / "index.md" not in linked:
            issues.append(f"NOT_INDEXED\t{index}\tentry={d.name}/")

    return issues


def is_misplaced_inline(filename: str) -> bool:
    """True if filename matches a pattern indicating it belongs in a typed subfolder.

    Wiki/guide/TODO notes belong inline at folder root per convention. Diary,
    convo, and design-doc files belong in dated subfolders. Filename patterns
    distinguish them: date-prefixed names and `-design`/`-convo`/`-diary`
    suffixes are signals of misplacement.
    """
    return any(p.search(filename) for p in MISPLACED_INLINE_PATTERNS)


def has_stacked_frontmatter(file: Path) -> bool:
    """Report possible stacked blocks; a thematic break may have the same shape."""
    try:
        return stacked_marker(file.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False


def walk_vault_for_stacked_frontmatter(vault_root: Path) -> list[str]:
    issues: list[str] = []
    for md in iter_markdown(vault_root):
        if has_stacked_frontmatter(md):
            issues.append(f"STACKED_FRONTMATTER\t{md}")
    return issues


def walk_managed(vault_root: Path, zone: str, *, index_coverage: bool) -> list[str]:
    all_issues: list[str] = []
    for folder in iter_paths(vault_root, zone):
        if folder.is_dir():
            all_issues.extend(audit_folder(folder, vault_root, index_coverage=index_coverage))

    return all_issues


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", dest="vault_root", type=Path, help="default: configured vault")
    parser.add_argument(
        "--index-coverage",
        action="store_true",
        default=None,
        help="check exhaustive navigation outside memory folders",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    vault_root = resolve_vault(args.vault_root)

    zones = [z for z in OrganizerPolicy.load().ai_managed if z not in AUDIT_SKIP_ZONES]
    issues: list[str] = []
    for zone in zones:
        issues.extend(walk_managed(vault_root, zone, index_coverage=bool(args.index_coverage)))
    issues.extend(walk_vault_for_stacked_frontmatter(vault_root))
    issues.extend(sweep(vault_root))

    if not issues:
        print("OK: no structural or convention issues found")
        return

    print("\n".join(issues))
