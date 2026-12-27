"""Native preview policy, screenshot freshness and workspace restoration."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from lib.vault_index.obsidian_cli import NativeObsidian
from lib.vault_index.preview import preview


def test_preview_policy(tmp_path, monkeypatch):
    monkeypatch.delenv("OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES", raising=False)

    def run(path="a.md", widget=None, width=800, actions=None):
        return asyncio.run(preview(tmp_path, path, widget, width, actions))

    for path, widget, message in [
        ("a.md", None, "server-approved"),
        ("a.txt", None, "Markdown"),
        ("a.md", "b.js", "HTML"),
        ("a.md", ".private/b.html", "visible"),
        ("automation-memory/a.md", None, "unprotected"),
    ]:
        with pytest.raises(ValueError, match=message):
            run(path, widget)
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES", json.dumps({"a.md": "1" * 64}))
    with pytest.raises(ValueError, match="server-approved"):
        run(widget="untrusted.html")
    with pytest.raises(ValueError, match="width"):
        run(width=10000)
    with pytest.raises(ValueError, match="actions"):
        run(actions=[{"action": "eval", "selector": "body"}])

    async def empty(self, *args):
        return {}

    monkeypatch.setattr(NativeObsidian, "run_json", empty)
    with pytest.raises(ValueError, match="no image"):
        run()


def test_native_script(tmp_path, monkeypatch):
    """Execute actual generated JS with mocked desktop, including the stale-pixel check."""
    harness = Path(__file__).with_name("preview_app.cjs").read_text()
    monkeypatch.setenv(
        "OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES", json.dumps({"a.md": "0" * 64, "w.html": "0" * 64})
    )

    async def evaluate(self, command, code, raw):
        assert (command, raw) == ("eval", "raw")
        source = harness.replace("/*PREVIEW*/", code.removeprefix("code="))
        result = await asyncio.to_thread(
            subprocess.run, ["node", "-"], input=source, capture_output=True, text=True, timeout=8
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    monkeypatch.setattr(NativeObsidian, "run_json", evaluate)
    result = asyncio.run(
        preview(
            tmp_path,
            "a.md",
            "w.html",
            600,
            [
                {"selector": "#slider", "action": "input", "value": "4"},
                {"selector": "#output", "action": "inspect"},
            ],
        )
    )
    assert result["observations"][1]["text"] == "4"
    assert result["widgetTheme"] == "dark"
    assert result["renderer"] == "app-embed"
