"""Directory discovery filtering and pagination."""

from pathlib import Path

from lib.vault_index.vault_listing import list_vault_files


def test_include_exclude_and_type_before_paging(tmp_path: Path):
    root = tmp_path / "wiki"
    for folder in ["a", "b", "c"]:
        (root / folder).mkdir(parents=True)
    for name in ["a/one.md", "a/two.png", "b/three.csv", "c/four.md", "five.csv", "six.MD"]:
        (root / name).touch()
    for offset, expected in enumerate(["wiki/a/one.md", "wiki/b/three.csv", "wiki/five.csv"]):
        report = list_vault_files(
            tmp_path,
            Path("wiki"),
            recursive=True,
            entry_type="file",
            include=["*.md", "*.csv"],
            exclude=["c/*", "*.png"],
            offset=offset,
            limit=1,
        )
        assert [item.path for item in report.entries] == [expected]
        assert report.next_offset == (offset + 1 if offset < 2 else None)
    directories = list_vault_files(
        tmp_path, Path("wiki"), recursive=True, entry_type="directory", exclude=["a"]
    )
    assert [item.path for item in directories.entries] == ["wiki/b", "wiki/c"]
    filtered = list_vault_files(tmp_path, Path("wiki"), recursive=True, include=["*.md"], pattern="a/*")
    assert [item.path for item in filtered.entries] == ["wiki/a/one.md"]
