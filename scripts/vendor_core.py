"""Refresh or verify the exact reviewed retrieval sources from a local checkout."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "obsidian_knowledge_vendor" / "memweave_core"


def snapshot(repo: Path, revision: str) -> dict[str, bytes]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(repo), *args])

    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    files = git("ls-tree", "-r", "--name-only", commit, "memweave_core").decode().splitlines()
    result = {Path(name).name: git("show", f"{commit}:{name}") for name in files}
    result["LICENSE"] = git("show", f"{commit}:LICENSE")
    result["REVISION"] = (commit + "\n").encode()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("--update", metavar="COMMIT")
    args = parser.parse_args()
    revision = args.update or (TARGET / "REVISION").read_text().strip()
    files = snapshot(args.repo, revision)
    TARGET.mkdir(exist_ok=True)
    if args.update:
        for name, content in files.items():
            (TARGET / name).write_bytes(content)
    if {p.name: p.read_bytes() for p in TARGET.iterdir() if p.is_file()} != files:
        raise SystemExit("vendored files differ; review additions, modifications and removals")


if __name__ == "__main__":
    main()
