"""Exercise the headless rendering boundary without a desktop app."""

import json
import subprocess

import pytest

from lib.vault_index.template_worker import render
from lib.vault_index.templates import create_from_template, list_templates


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "Templates"
    folder.mkdir()
    return folder


def test_discover_visible_files_only(tmp_path):
    assert list_templates(tmp_path) == {"templates": []}
    folder = tmp_path / "Templates"
    (folder / "Daily").mkdir(parents=True)
    (folder / "Daily/a.md").write_text("note")
    (folder / "daily.md").symlink_to(folder / "Daily/a.md")
    (folder / ".hidden.md").touch()
    (folder / "foo.css").touch()
    assert list_templates(tmp_path) == {"templates": ["Daily/a"]}
    with pytest.raises(ValueError, match="unknown note"):
        create_from_template(tmp_path, "../private")


def test_period_helper(folder, tmp_path):
    (tmp_path / "preferences.yaml").write_text(
        "note_templates:\n  timezone: America/Los_Angeles\n  names: {weekly: review, missing: absent}\n"
    )
    (folder / "fragment.md").write_text("hidden")
    (folder / "review.md").write_text(
        "<%* const week = await tp.user.period.week(tp); -%>\n"
        "---\nweek: <% week %>\n---\n"
        '[[<% tp.date.now("YYYY-[W]WW", 7, week, "YYYY-[W]WW") %>]]\n'
        '<%_* await tp.file.move("Journal/Weekly/" + week); -%>\n'
    )
    assert list_templates(tmp_path) == {"templates": ["weekly"]}
    with pytest.raises(ValueError, match="missing template resource"):
        create_from_template(tmp_path, "weekly")
    (folder / "Scripts").mkdir()
    (folder / "Scripts/period.js").write_text(
        'module.exports = {week: async tp => tp.date.now("YYYY-[W]WW")};'
    )
    path = create_from_template(tmp_path, "weekly", date="2021-01-01")
    assert path == "Journal/Weekly/2020-W53.md"
    assert (tmp_path / path).read_text() == "---\nweek: 2020-W53\n---\n[[2021-W01]]"
    with pytest.raises(FileExistsError):
        create_from_template(tmp_path, "weekly", date="2020-12-31")
    assert not (tmp_path / "Untitled.md").exists()


def test_title_include_and_explicit_destination(tmp_path, folder):
    (folder / "note.md").write_text(
        '<%* const title = await tp.system.prompt("Note title"); await tp.file.move("Inbox/" + title); -%>\n'
        '<% title %> <% tp.date.now("YYYY-MM-DD", 1) %> <% await tp.file.include("[[part]]") %>'
    )
    with pytest.raises(ValueError, match="expected one"):
        create_from_template(tmp_path, "note")
    (folder / "part.md").write_text("section<% tp.file.cursor() %>")
    with pytest.raises(ValueError, match="Supply title"):
        create_from_template(tmp_path, "note")
    title = 'She said "hello"'
    path = create_from_template(tmp_path, "note", title, "2024-02-28", "test/result")
    assert path == "test/result.md"
    assert (tmp_path / path).read_text() == title + " 2024-02-29 section"


def test_worker_isolated_and_async():
    def run(source):
        return render(json.dumps({"source": source, "path": "Title.md", "now": "2026-05-06", "scripts": {}}))

    assert json.loads(run('<%* await tp.file.rename("(Test) {{title}}"); %><% tp.file.title %>')) == {
        "path": "(Test) Title.md",
        "content": "(Test) Title",
    }
    with pytest.raises(ValueError, match="require"):
        run('<% require("fs") %>')


@pytest.mark.parametrize(
    "source",
    [
        '<% tp.file.move("../escape") %>content',
        '<% tp.file.move(".obsidian/config") %>content',
        '<% tp.file.move("a\\nb") %>content',
        "<% tp.system.clipboard() %>",
        "<%* return; %>",
        "<%* while (true) {} %>",
        "<% unfinished",
    ],
)
def test_render_failure_never_publishes(tmp_path, folder, source):
    (folder / "template.md").write_text(source)
    with pytest.raises(ValueError):
        create_from_template(tmp_path, "template", title="initial")
    assert list(tmp_path.glob("*.md")) == []


def test_bad_inputs_and_limits(tmp_path, folder, monkeypatch):
    file = folder / "basic.md"
    file.write_text("{{title}}")
    with pytest.raises(ValueError, match="title or path"):
        create_from_template(tmp_path, "basic")
    with pytest.raises(ValueError, match="not a path"):
        create_from_template(tmp_path, "basic", title="a/b")
    with pytest.raises(ValueError, match="day"):
        create_from_template(tmp_path, "basic", date="2026-02-29")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        create_from_template(tmp_path, "basic", date="20260228")
    with monkeypatch.context() as patch:

        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired("render", 3)

        patch.setattr(subprocess, "run", timeout)
        with pytest.raises(ValueError, match="timed out"):
            create_from_template(tmp_path, "basic")
    (tmp_path / "preferences.yaml").write_text("note_templates: {timezone: Unknown/Zone}\n")
    with pytest.raises(ValueError, match="timezone"):
        create_from_template(tmp_path, "basic")
    file.write_text("x" * 1_048_577)
    with pytest.raises(ValueError, match="1 MiB"):
        create_from_template(tmp_path, "basic")


def test_configured_destination_and_override(tmp_path, folder):
    (tmp_path / "preferences.yaml").write_text('note_templates:\n  paths:\n    book: "library/{{title}}"\n')
    (folder / "book.md").write_text('<% tp.file.move("Legacy/Title") %># {{title}}')
    with pytest.raises(ValueError, match="supply a title"):
        create_from_template(tmp_path, "book")
    assert create_from_template(tmp_path, "book", title="Novel") == "library/Novel.md"
    assert create_from_template(tmp_path, "book", title="Novel", path="Other") == "Other.md"
    assert not (tmp_path / "Legacy").exists()
