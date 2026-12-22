"""Structural emptiness depends on visible bodies, not navigation coverage."""

from pathlib import Path

import pytest

from gardener.audit import walk_managed


@pytest.mark.parametrize("coverage", [False, True])
def test_overview_counts_for_ancestors_without_a_second_memory_map(tmp_path: Path, coverage: bool) -> None:
    root = tmp_path / "wiki"
    overview = root / "topic" / "nested"
    overview.mkdir(parents=True)
    (overview / "index.md").write_text("---\ntags: [ops]\n---\n# Recovery\nRestore snapshots first.\n")
    (root / "memory").mkdir()
    (root / "memory" / "MEMORY.md").write_text("# Memory\n")
    (root / "index.md").write_text("# Wiki\n[[topic/index]]\n")
    (root / "topic" / "index.md").write_text("# Topic\n[[nested/index]]\n")
    assert walk_managed(tmp_path, "wiki", index_coverage=coverage) == []


@pytest.mark.parametrize(
    "body", ["", " \n", "---\ntitle: Topic\n---\n# Topic\n\n## Notes\n", "# Topic\n<!-- TODO -->\n"]
)
def test_stub_and_excluded_content_dont_populate_folder(tmp_path: Path, body: str) -> None:
    root = tmp_path / "wiki"
    (root / "_sources").mkdir(parents=True)
    (root / "_sources" / "index.md").write_text("Excluded")
    (root / "index.md").write_text(body)
    (root / "empty").mkdir()
    (root / "outside").symlink_to(tmp_path)
    assert walk_managed(tmp_path, "wiki", index_coverage=True) == [
        f"EMPTY_FOLDER\t{root}",
        f"EMPTY_FOLDER\t{root / 'empty'}",
    ]


@pytest.mark.parametrize("body", ["---\nmalformed", "# Archive\n[[replacement]]\n"])
def test_uncertain_or_redirect_map_is_not_empty(tmp_path: Path, body: str) -> None:
    root = tmp_path / "wiki"
    root.mkdir()
    (root / "index.md").write_text(body)
    assert walk_managed(tmp_path, "wiki", index_coverage=False) == []
