"""Regression tests for hook registration and durable-note capture instructions."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from hookslib.capture import build_reason, capture_session_key, main, resolve_capture_vault

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("source", ["startup", "resume", "compact", "clear"])
def test_claude_session_events_register_recall_and_doctor(source: str) -> None:
    config = json.loads(_read(".claude-plugin/plugin.json"))
    commands = [
        hook["command"]
        for group in config["hooks"]["SessionStart"]
        if re.fullmatch(group["matcher"], source)
        for hook in group["hooks"]
    ]
    assert any("hooks/recall-init.py" in command for command in commands)
    assert any("hooks/doctor.py" in command for command in commands)


@pytest.mark.parametrize("source", ["startup", "resume", "compact", "clear"])
def test_codex_session_events_register_recall(source: str) -> None:
    config = json.loads(_read("hooks/codex-hooks.json"))
    commands = [
        hook["command"]
        for group in config["hooks"]["SessionStart"]
        if re.fullmatch(group["matcher"], source)
        for hook in group["hooks"]
    ]
    assert any("--kind recall-init" in command for command in commands)


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_capture_uses_verified_filesystem_writes_without_cli_placeholders() -> None:
    skill = _read("skills/obsidian-knowledge/SKILL.md")

    assert "obsidian-knowledge write" in skill
    assert "note first" in skill
    assert "no separate readback" in skill
    assert "obsidian vault=" not in skill
    assert "create the empty file" not in skill
    assert "content=" not in skill


def test_general_skill_uses_configured_verified_vault_io() -> None:
    skill = _read("skills/obsidian-knowledge/SKILL.md")

    assert "obsidian-knowledge read" in skill
    assert "obsidian-knowledge write" in skill
    assert "/Users/ricardo/" not in skill
    assert "cat >" not in skill
    assert "echo " not in skill


def test_changelog_capture_never_requires_a_shared_index() -> None:
    capture_surfaces = (
        "hooks/hookslib/capture.py",
        "skills/obsidian-knowledge/SKILL.md",
        "skills/vault-organizer/SKILL.md",
        "skills/vault-organizer/lib/state-files.md",
    )

    for path in capture_surfaces:
        text = _read(path)
        assert "Immediately add" not in text, path
        assert "Add the new changelog file" not in text, path

    assert "do not edit a shared changelog index" in build_reason("/vault").lower()
    assert "index_path" not in _read("hooks/hookslib/capture.py")
    assert "do not create or update `changelog/index.md`" in _read(
        "skills/vault-organizer/lib/state-files.md"
    )
    assert "Utility\nzone is excluded" in _read("skills/vault-organizer/lib/state-files.md")


def test_manifests_register_one_capture_hook() -> None:
    codex = json.loads(_read("hooks/codex-hooks.json"))
    claude = json.loads(_read(".claude-plugin/plugin.json"))

    codex_commands = [
        hook["command"]
        for group in codex["hooks"]["Stop"]
        for hook in group["hooks"]
        if "capture" in hook["command"] or "changelog" in hook["command"] or "convos" in hook["command"]
    ]
    claude_commands = [
        hook["command"]
        for group in claude["hooks"]["Stop"]
        for hook in group["hooks"]
        if "capture" in hook["command"] or "changelog" in hook["command"] or "convos" in hook["command"]
    ]

    assert codex_commands == ["obsidian-knowledge _hook stop --kind capture-session"]
    assert claude_commands == ["uv run --script ${CLAUDE_PLUGIN_ROOT}/hooks/capture-session.py"]


@pytest.mark.parametrize("manifest", ["hooks/codex-hooks.json", ".claude-plugin/plugin.json"])
def test_session_start_requires_explicit_guard_installation(manifest: str) -> None:
    config = json.loads(_read(manifest))
    commands = [hook["command"] for group in config["hooks"]["SessionStart"] for hook in group["hooks"]]

    assert commands
    assert all("install-rules" not in command and "--install-guards" not in command for command in commands)


def test_capture_routes_to_merged_skill_without_overriding_user_policy() -> None:
    reason = build_reason("/vault")
    skill = _read("skills/obsidian-knowledge/SKILL.md")
    primer = _read("hooks/hookslib/primer.py")

    assert "Since the last review" in reason
    assert "obsidian-knowledge skill" in reason
    assert "remember-conversations" not in reason
    assert "remember-conversations" not in primer
    assert not (ROOT / "skills/remember-conversations/SKILL.md").exists()
    assert "at most one durable wiki note" not in reason
    assert "one-sentence durable, novel delta" not in reason
    assert "Default output for any Q&A" not in skill
    assert "Notes must be self-contained" in skill
    assert "In doubt for educational Q&A" not in skill
    assert "Always preserve user's questions" not in skill
    assert "Single session can produce multiple types" not in skill
    assert "### Always" not in skill
    assert "Don't create notes if they aren't necessary" in skill
    assert "at most 20 bullets or 6000 characters" in " ".join(skill.split())
    assert "second generated memory/index.md" in skill


def test_capture_prompt_gates_retrieval_on_a_qualifying_item() -> None:
    # Instruction contract, not a claim that a model follows the instruction.
    decision, skip, capture, _changelog = build_reason("/vault").split("\n\n")
    assert "what new evidence" in decision
    assert "user corrections" in decision
    assert "vault_papercut" in decision
    assert "duplicates" in decision
    assert not re.search(r"\b(search|read|look up)\b", decision, re.IGNORECASE)
    assert skip == (
        "If nothing qualifies, return no visible response whatsoever, including acknowledgments. "
        "Do not search or read the vault."
    )
    assert capture.startswith("Otherwise, search the vault for existing coverage.")
    assert (
        "Decide what merits saving before searching for existing coverage. "
        "A reminder alone does not warrant a search or note."
    ) in _read("skills/obsidian-knowledge/SKILL.md").replace("\n", " ")


def test_capture_session_key_is_absent_without_session_identity() -> None:
    assert capture_session_key(None) is None
    assert capture_session_key("") is None


def test_capture_reason_without_session_key_limits_changelog_work_to_warranted_entries() -> None:
    reason = build_reason("/vault")
    assert "If a changelog entry is warranted" in reason
    assert "Search current-day fragments" not in reason
    assert "*-session-" not in reason


def test_capture_vault_resolution_requires_unambiguous_destination(monkeypatch) -> None:
    monkeypatch.setattr("hookslib.capture.load_vault_roots", lambda: ["/first", "/second"])
    monkeypatch.setattr("hookslib.capture.matching_vault_root", lambda cwd, roots: None)
    assert resolve_capture_vault("/outside") is None


def test_capture_main_is_silent_without_resolved_vault(monkeypatch) -> None:
    monkeypatch.setattr("hookslib.capture.read_input", lambda: {"session_id": "session"})
    monkeypatch.setattr("hookslib.capture.resolve_capture_vault", lambda cwd: None)
    assert main() == 0


def test_capture_storage_or_registry_failure_is_optional(monkeypatch):
    def unavailable(cwd):
        raise OSError("registry unavailable")

    monkeypatch.setattr("hookslib.capture.resolve_capture_vault", unavailable)
    assert main() == 0


def test_codex_does_not_register_unsupported_parent_index_reminder():
    config = json.loads(_read("hooks/codex-hooks.json"))
    commands = [hook["command"] for group in config["hooks"]["Stop"] for hook in group["hooks"]]
    assert all("nudge-index-sync" not in command for command in commands)


@pytest.mark.parametrize("name", ["obsidian-knowledge", "vault-organizer", "knowledge-curator"])
@pytest.mark.parametrize("skills_dir", ["skills", "plugins/obsidian-knowledge/skills"])
def test_skill_resources_resolve_in_source_and_codex_package(name: str, skills_dir: str) -> None:
    skills = ROOT / skills_dir
    skill = skills / name / "SKILL.md"
    links = re.findall(r"\]\(([^:/\s)#][^:\s)#]*\.md)(?:#[^)]+)?\)", skill.read_text(encoding="utf-8"))
    for link in links:
        target = (skill.parent / link).resolve()
        assert target.is_relative_to(skills), (skill, link)
        assert target.is_file(), (skill, link)
    organization = [link for link in links if link.endswith("/organization.md")]
    assert len(organization) == 1
    assert (skill.parent / organization[0]).samefile(skills / "obsidian-knowledge/references/organization.md")
