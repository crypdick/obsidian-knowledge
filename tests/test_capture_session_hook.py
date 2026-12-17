"""Integration tests for the consolidated selective capture Stop hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hookslib.stop_hook import session_state_key

PLUGIN_ROOT = Path(__file__).parent.parent
CAPTURE_KIND = "capture-session"


def _transcript(tmp_path: Path, messages: int) -> Path:
    path = tmp_path / "transcript.jsonl"
    lines = [
        json.dumps({"type": "user", "message": {"role": "user", "content": f"message {i}"}})
        for i in range(messages)
    ]
    path.write_text("\n".join(lines) + "\n")
    return path


def _run(kind: str, payload: dict, *, cwd: Path, env: dict) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "lib.vault_index.cli", "_hook", "stop", "--kind", kind],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**env, "PYTHONPATH": str(PLUGIN_ROOT)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout else {}


def _payload(tmp_path: Path, *, messages: int = 1, active: bool = False) -> dict:
    return {
        "session_id": f"capture-{uuid.uuid4()}",
        "stop_hook_active": active,
        "transcript_path": str(_transcript(tmp_path, messages)),
    }


def test_capture_hook_uses_sole_configured_vault_from_repo_cwd(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    outside = tmp_path / "outside"
    outside.mkdir()

    output = _run(CAPTURE_KIND, _payload(tmp_path), cwd=outside, env=env)

    assert output["decision"] == "block"
    assert str(vault / "Utility" / "obsidian-knowledge" / "changelog") in output["reason"]


def test_capture_hook_is_silent_without_a_configured_vault(tmp_path):
    home = tmp_path / "empty-home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    assert _run(CAPTURE_KIND, _payload(tmp_path), cwd=outside, env={"HOME": str(home)}) == {}


def test_capture_hook_does_not_guess_between_multiple_vaults(tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "obsidian-knowledge"
    config.mkdir(parents=True)
    first = tmp_path / "vault-one"
    second = tmp_path / "vault-two"
    outside = tmp_path / "outside"
    first.mkdir()
    second.mkdir()
    outside.mkdir()
    (config / "vaults.yaml").write_text(f"vaults:\n  - {first}\n  - {second}\n")

    assert _run(CAPTURE_KIND, _payload(tmp_path), cwd=outside, env={"HOME": str(home)}) == {}


def test_capture_hook_routes_to_merged_skill_inside_vault(tmp_path, subprocess_vault):
    vault, env = subprocess_vault

    payload = _payload(tmp_path)
    output = _run(CAPTURE_KIND, payload, cwd=vault, env=env)

    assert output["decision"] == "block"
    reason = output["reason"]
    assert "If nothing qualifies, return no visible response" in reason
    assert "obsidian-knowledge skill" in reason
    assert "remember-conversations" not in reason
    assert "Otherwise, search the vault for existing coverage" in reason
    assert "at most one durable wiki note" not in reason
    key = session_state_key(payload["session_id"])[:10]
    assert f"*-session-{key}.md" in reason


def test_same_user_message_generation_emits_once(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = _payload(tmp_path)

    first = _run(CAPTURE_KIND, payload, cwd=vault, env=env)
    second = _run(CAPTURE_KIND, payload, cwd=vault, env=env)

    assert first["decision"] == "block"
    assert second == {}


def _expire_cooldown(payload):
    key = session_state_key(payload["session_id"])
    os.utime(f"/tmp/.obsidian-hook-{CAPTURE_KIND}-{key}", (0, 0))


def test_capture_needs_both_cooldown_and_new_turn(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = _payload(tmp_path)

    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env)["decision"] == "block"
    _transcript(tmp_path, 2)
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env) == {}
    _expire_cooldown(payload)
    # A delayed retry of the suppressed turn must not emit either.
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env) == {}
    _transcript(tmp_path, 3)
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env)["decision"] == "block"


def test_concurrent_capture_calls_share_one_claim(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = _payload(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outputs = list(executor.map(lambda _: _run(CAPTURE_KIND, payload, cwd=vault, env=env), range(2)))

    assert sum(output.get("decision") == "block" for output in outputs) == 1


def test_stop_hook_continuation_is_silent(tmp_path, subprocess_vault):
    vault, env = subprocess_vault

    assert _run(CAPTURE_KIND, _payload(tmp_path, active=True), cwd=vault, env=env) == {}


def test_missing_transcript_claims_once_per_session(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = {"session_id": f"capture-no-transcript-{uuid.uuid4()}"}

    first = _run(CAPTURE_KIND, payload, cwd=vault, env=env)
    second = _run(CAPTURE_KIND, payload, cwd=vault, env=env)

    assert first["decision"] == "block"
    assert second == {}


def test_concurrent_capture_calls_without_transcript_claim_atomically(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = {"session_id": f"capture-no-transcript-race-{uuid.uuid4()}"}

    with ThreadPoolExecutor(max_workers=2) as executor:
        outputs = list(executor.map(lambda _: _run(CAPTURE_KIND, payload, cwd=vault, env=env), range(2)))

    assert sum(output.get("decision") == "block" for output in outputs) == 1


def test_codex_hook_and_goal_continuations_do_not_rearm_capture(tmp_path, subprocess_vault):
    vault, env = subprocess_vault
    payload = _payload(tmp_path)
    transcript = Path(payload["transcript_path"])

    def append_user(text):
        with transcript.open("a") as handle:
            handle.write(
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": text}],
                        },
                    }
                )
                + "\n"
            )

    transcript.write_text("")
    append_user("Please review the code")
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env)["decision"] == "block"
    _expire_cooldown(payload)
    append_user('<hook_prompt hook_run_id="stop:1">Capture once</hook_prompt>')
    append_user('<codex_internal_context source="goal">Continue</codex_internal_context>')
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env) == {}
    append_user("Here is a new decision to remember")
    assert _run(CAPTURE_KIND, payload, cwd=vault, env=env)["decision"] == "block"


def test_capture_without_transcript_does_not_rearm_when_time_passes(monkeypatch):
    from hookslib.stop_hook import capture_debounce

    payload = {"session_id": f"no-transcript-{uuid.uuid4()}"}
    monkeypatch.setattr("hookslib.stop_hook.time.time", lambda: 1000)
    assert capture_debounce(payload) is False
    monkeypatch.setattr("hookslib.stop_hook.time.time", lambda: 5000)
    assert capture_debounce(payload) is True


def test_capture_without_session_identity_is_silent():
    from hookslib.stop_hook import capture_debounce

    assert capture_debounce({}) is True
