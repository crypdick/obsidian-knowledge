"""Commented examples must not count as links or become repair targets."""

from pathlib import Path

import pytest
from hookslib.patterns import find_wikilink_ext_violations
from markdown_spans import markdown_text

from gardener.audit import extract_wikilink_targets
from gardener.links import rewrite_source
from gardener.questions import scan_file


def test_comment_boundaries_preserve_visible_links_and_offsets(tmp_path: Path) -> None:
    text = "[[old.md]] <!-- [[old.md]]\n```\n[[old.md]] --> [[old.md]]\n"
    assert find_wikilink_ext_violations(text) == [(1, "[[old.md]]"), (3, "[[old.md]]")]
    assert extract_wikilink_targets("<!-- [[hidden]] --> [[shown]]") == {"shown"}
    folder = tmp_path / "wiki"
    folder.mkdir()
    path = folder / "source.md"
    path.write_text(text)
    assert rewrite_source(tmp_path, "wiki/source.md", "old.md", "new") == 2
    assert path.read_text() == "[[new]] <!-- [[old.md]]\n```\n[[old.md]] --> [[new]]\n"


@pytest.mark.parametrize(
    "prefix",
    [
        "`<!--` ",
        "```md\n<!--\n```\n",
        "    <!--\n",
        r"\<!-- ",
        "<!-- ` --> ",
        "<!-- [[hidden.md]] --><!-- --> ",
        "`unmatched\n~~~\n<!--\n~~~\n",
    ],
)
def test_only_active_comments_hide_links(prefix: str) -> None:
    assert extract_wikilink_targets(prefix + "[[shown]]") == {"shown"}


def test_unterminated_comment_masks_rest_without_moving_newlines() -> None:
    assert markdown_text("a<!--\r\nb") == "a    \r\n "


def test_unterminated_fence_masks_comment_delimiters() -> None:
    assert markdown_text("~~~\n<!--") == "   \n    "


def test_question_examples_in_comments_are_not_reported(tmp_path: Path) -> None:
    path = tmp_path / "topic.md"
    path.write_text("<!--\n> [!question]\n> Ignore?\n-->\n> [!question]\n> Visible?\n")
    assert scan_file(path) == [(5, "Visible?")]
