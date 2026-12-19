"""Unit tests for scan-vault-secrets known-leaked literal blacklist."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.secret_scanner import WEAK, configure_vault, run_stop
from tests.secret_scanner import hook_module as hook_module


class TestLoadKnownLeaked:
    def test_missing_file_returns_empty(self, tmp_path, hook_module):
        assert hook_module.load_known_leaked(str(tmp_path)) == []

    def test_reads_one_literal_per_line(self, tmp_path, hook_module):
        (tmp_path / ".secrets.known-leaked").write_text("alpha\nbeta\ngamma\n")
        assert hook_module.load_known_leaked(str(tmp_path)) == [
            "alpha",
            "beta",
            "gamma",
        ]

    def test_skips_blank_and_comment_lines(self, tmp_path, hook_module):
        (tmp_path / ".secrets.known-leaked").write_text(
            "# leading comment\nalpha\n\n  # indented comment\nbeta\n\n"
        )
        assert hook_module.load_known_leaked(str(tmp_path)) == ["alpha", "beta"]

    def test_strips_whitespace(self, tmp_path, hook_module):
        (tmp_path / ".secrets.known-leaked").write_text("  alpha  \n\tbeta\t\n")
        assert hook_module.load_known_leaked(str(tmp_path)) == ["alpha", "beta"]

    def test_unreadable_file_returns_empty(self, tmp_path, hook_module):
        # Pass a path that doesn't exist by giving a non-directory parent.
        assert hook_module.load_known_leaked(str(tmp_path / "nope")) == []


class TestScanKnownLeaked:
    """`scan_known_leaked(vault_root, rel_paths, literals)` greps each
    vault-relative path under `vault_root` for every literal and
    returns `(total_matches, files_with_matches, sample)`. Sample
    entries look like `<rel_path>:<lineno> :: known-leaked literal #<n>`
    so the reminder never repeats the leaked value into agent context.
    """

    def test_no_paths_or_no_literals(self, tmp_path, hook_module):
        (tmp_path / "a.md").write_text("alpha")
        assert hook_module.scan_known_leaked(str(tmp_path), [], ["alpha"]) == (0, 0, [])
        assert hook_module.scan_known_leaked(str(tmp_path), ["a.md"], []) == (0, 0, [])

    def test_finds_single_match(self, tmp_path, hook_module):
        (tmp_path / "a.md").write_text("line one\nthe alpha is here\nline three\n")
        total, files, sample = hook_module.scan_known_leaked(str(tmp_path), ["a.md"], ["alpha"])
        assert total == 1
        assert files == 1
        assert len(sample) == 1
        assert "a.md:2" in sample[0]
        assert "alpha" not in sample[0]

    def test_counts_all_occurrences_across_files(self, tmp_path, hook_module):
        (tmp_path / "a.md").write_text("alpha\nalpha\n")
        (tmp_path / "b.md").write_text("alpha\nbeta\n")
        total, files, _ = hook_module.scan_known_leaked(str(tmp_path), ["a.md", "b.md"], ["alpha", "beta"])
        assert total == 4
        assert files == 2

    def test_sample_capped_at_limit(self, tmp_path, hook_module):
        # Write 20 occurrences; sample should cap at KNOWN_LEAKED_SAMPLE_LIMIT.
        (tmp_path / "a.md").write_text("alpha\n" * 20)
        total, _, sample = hook_module.scan_known_leaked(str(tmp_path), ["a.md"], ["alpha"])
        assert total == 20
        assert len(sample) == hook_module.KNOWN_LEAKED_SAMPLE_LIMIT

    def test_multiple_literals_on_same_line_each_count(self, tmp_path, hook_module):
        (tmp_path / "a.md").write_text("alpha and beta together\n")
        total, files, sample = hook_module.scan_known_leaked(str(tmp_path), ["a.md"], ["alpha", "beta"])
        assert total == 2
        assert files == 1
        # Sample contains entries for each literal that matched.
        assert sorted(sample) == ["a.md:1 :: known-leaked literal #1", "a.md:1 :: known-leaked literal #2"]

    def test_unreadable_file_skipped_not_raised(self, tmp_path, hook_module):
        (tmp_path / "a.md").write_text("alpha\n")
        total, files, _ = hook_module.scan_known_leaked(str(tmp_path), ["a.md", "nope.md"], ["alpha"])
        assert total == 1
        assert files == 1

    def test_substring_match_inside_word(self, tmp_path, hook_module):
        # Literal match is a plain substring — `alpha` matches even when
        # wrapped in markdown formatting (e.g. backticks). Important:
        # dictionary substrings will also match (by design — the user
        # curates the blacklist).
        (tmp_path / "a.md").write_text("scanning for `alpha` in vault\n")
        total, _, _ = hook_module.scan_known_leaked(str(tmp_path), ["a.md"], ["alpha"])
        assert total == 1

    def test_sample_paths_are_vault_relative(self, tmp_path, hook_module):
        # Nested file: ensure reported sample uses vault-relative path.
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "a.md").write_text("alpha\n")
        rel = "sub/a.md"
        _, _, sample = hook_module.scan_known_leaked(str(tmp_path), [rel], ["alpha"])
        assert sample == [f"{rel}:1 :: known-leaked literal #1"]


def test_scan_policy_requires_readable_current_version(tmp_path, hook_module):
    baseline = tmp_path / ".secrets.baseline"
    assert not hook_module.scan_policy_is_current(baseline)
    baseline.write_text("not json")
    assert not hook_module.scan_policy_is_current(baseline)
    baseline.write_text('{"vault_filter_revision": 0}')
    assert not hook_module.scan_policy_is_current(baseline)
    # Revision 1 hooks wrote only the legacy key; that baseline needs a rescan.
    baseline.write_text('{"vault_scan_policy": 1}')
    assert not hook_module.scan_policy_is_current(baseline)
    baseline.write_text(f'{{"vault_filter_revision": {hook_module.SCAN_POLICY_VERSION}}}')
    assert hook_module.scan_policy_is_current(baseline)


def test_saved_baseline_contains_only_current_scan_policy(tmp_path, hook_module):
    (tmp_path / "note.md").write_text("plain\n")
    baseline = tmp_path / ".secrets.baseline"
    hook_module.run_scan(baseline, str(tmp_path), ["note.md"], ["note.md"])
    data = json.loads(baseline.read_text())
    assert "vault_scan_policy" not in data
    assert data["vault_filter_revision"] == hook_module.SCAN_POLICY_VERSION


def test_baseline_staging_never_creates_visible_vault_entries(tmp_path, hook_module, monkeypatch):
    from detect_secrets.core import baseline as ds_baseline

    note = tmp_path / "note.md"
    note.write_text("plain\n")
    baseline = tmp_path / ".secrets.baseline"
    save = ds_baseline.save_to_file
    staged = []

    def capture(collection, filename):
        target = Path(filename)
        staged.append(target)
        assert target.parent == baseline.parent
        assert target.name.startswith(".")
        assert sorted(path.name for path in tmp_path.iterdir() if not path.name.startswith(".")) == [
            "note.md"
        ]
        save(collection, filename)

    monkeypatch.setattr(ds_baseline, "save_to_file", capture)
    hook_module.run_scan(baseline, str(tmp_path), ["note.md"], ["note.md"])
    assert staged and all(not path.exists() for path in staged)
    assert hook_module.scan_policy_is_current(baseline)


def test_find_files_filters_noise_without_timestamp_cutoff(tmp_path, hook_module):
    (tmp_path / "new.md").write_text("new")
    (tmp_path / "old.md").write_text("old")
    os.utime(tmp_path / "old.md", (0, 0))
    (tmp_path / "image.png").write_bytes(b"image")
    (tmp_path / "sheet.xls").write_bytes(b"binary")
    (tmp_path / "data.xml").write_text("<a/>")
    (tmp_path / ".secrets.baseline").write_text("state")
    (tmp_path / ".secrets.known-leaked").write_text("secret")
    for folder in (".hidden", "_sources"):
        directory = tmp_path / folder
        directory.mkdir()
        (directory / "ignored.md").write_text("ignored")
    os.mkfifo(tmp_path / "pipe.md")
    assert set(hook_module.find_files(str(tmp_path))) == {"new.md", "old.md"}


def test_find_files_skips_file_removed_during_walk(tmp_path, hook_module, monkeypatch):
    note = tmp_path / "vanished.md"
    note.write_text("content")
    original = hook_module.os.stat

    def vanished(path, *args, **kwargs):
        if str(path) == str(note):
            raise FileNotFoundError("vanished")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(hook_module.os, "stat", vanished)
    assert hook_module.find_files(str(tmp_path)) == []


def test_corrupt_baseline_is_rebuilt_from_scratch(tmp_path, hook_module):
    note = tmp_path / "note.md"
    note.write_text('password="synthetic-weak-password"\n')  # pragma: allowlist secret
    baseline = tmp_path / ".secrets.baseline"
    baseline.write_text("corrupt")

    hook_module.run_scan(baseline, str(tmp_path), ["note.md"], ["note.md"])

    assert hook_module.scan_policy_is_current(baseline)
    assert hook_module.count_unaudited(baseline)[0] == 1


def test_count_unaudited_handles_missing_file_and_caps_sample(tmp_path, hook_module):
    baseline = tmp_path / ".secrets.baseline"
    assert hook_module.count_unaudited(baseline) == (0, [])
    findings = [
        {"is_secret": None, "line_number": line, "type": "Synthetic"}
        for line in range(hook_module.UNAUDITED_SAMPLE_LIMIT + 2)
    ]
    findings.append({"is_secret": False, "line_number": 99, "type": "Audited"})
    baseline.write_text(json.dumps({"results": {"note.md": findings}}))

    count, sample = hook_module.count_unaudited(baseline)
    assert count == hook_module.UNAUDITED_SAMPLE_LIMIT + 2
    assert len(sample) == hook_module.UNAUDITED_SAMPLE_LIMIT


def test_manual_mode_reports_outsideconfigure_vault(tmp_path, hook_module, monkeypatch, capsys):
    monkeypatch.setattr(hook_module, "is_in_vault", lambda cwd: False)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main(["--manual"])
    assert stopped.value.code == 1
    assert "Not inside a configured vault root" in capsys.readouterr().err


def test_hook_mode_is_silent_outsideconfigure_vault(tmp_path, hook_module, monkeypatch):
    monkeypatch.setattr(hook_module, "is_in_vault", lambda cwd: False)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main([])
    assert stopped.value.code == 0


def test_hook_mode_honors_cooldown_before_scanning(tmp_path, hook_module, monkeypatch):
    monkeypatch.setattr(hook_module, "is_in_vault", lambda cwd: True)
    monkeypatch.setattr(hook_module, "read_input", lambda: {"session_id": "session"})
    monkeypatch.setattr(hook_module, "in_cooldown", lambda payload, marker_basename: True)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main([])
    assert stopped.value.code == 0


@pytest.mark.parametrize("manual", [False, True])
def test_scan_handles_vault_registry_changing_during_startup(
    tmp_path, hook_module, monkeypatch, capsys, manual
):
    monkeypatch.setattr(hook_module, "is_in_vault", lambda cwd: True)
    monkeypatch.setattr(hook_module, "read_input", dict)
    monkeypatch.setattr(hook_module, "in_cooldown", lambda payload, marker_basename: False)
    monkeypatch.setattr(hook_module, "load_vault_roots", list)
    monkeypatch.setattr(hook_module, "matching_vault_root", lambda cwd, roots: None)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main(["--manual"] if manual else [])
    assert stopped.value.code == (1 if manual else 0)
    if manual:
        assert "cwd not inside any configured vault" in capsys.readouterr().err


def _stub_main_scan(hook_module, monkeypatch, tmp_path, *, count=0, leaked=0):
    monkeypatch.setattr(hook_module, "is_in_vault", lambda cwd: True)
    monkeypatch.setattr(hook_module, "matching_vault_root", lambda cwd, roots: str(tmp_path))
    monkeypatch.setattr(hook_module, "load_vault_roots", lambda: [str(tmp_path)])
    monkeypatch.setattr(hook_module, "find_files", lambda root: [])
    monkeypatch.setattr(hook_module, "scan_policy_is_current", lambda path: False)
    monkeypatch.setattr(hook_module, "run_scan", lambda *args: {})
    monkeypatch.setattr(hook_module, "count_unaudited", lambda path: (count, ["note.md:1 (Synthetic)"]))
    monkeypatch.setattr(
        hook_module, "record_alerts", lambda path, limit: (count, ["note.md:1 (Synthetic)"], [])
    )
    monkeypatch.setattr(hook_module, "sync_needs_attention", lambda root, paths: None)
    monkeypatch.setattr(hook_module, "load_known_leaked", lambda root: ["leaked"] if leaked else [])
    monkeypatch.setattr(
        hook_module,
        "scan_known_leaked",
        lambda root, paths, literals: (leaked, 1, ["note.md:1 :: leaked"]),
    )


def test_manual_mode_reports_clean_and_findings(tmp_path, hook_module, monkeypatch, capsys):
    _stub_main_scan(hook_module, monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main(["--manual"])
    assert stopped.value.code == 0
    assert "detect-secrets: clean" in capsys.readouterr().out

    _stub_main_scan(hook_module, monkeypatch, tmp_path, count=1, leaked=1)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main(["--manual"])
    assert stopped.value.code == 0
    output = capsys.readouterr().out
    assert "unaudited finding" in output
    assert "Known-leaked literal" in output


def test_hook_mode_emits_only_when_findings_exist(tmp_path, hook_module, monkeypatch):
    _stub_main_scan(hook_module, monkeypatch, tmp_path)
    monkeypatch.setattr(hook_module, "read_input", dict)
    monkeypatch.setattr(hook_module, "in_cooldown", lambda payload, marker_basename: False)
    emitted = []
    monkeypatch.setattr(hook_module, "emit_block", emitted.append)
    with pytest.raises(SystemExit) as stopped:
        hook_module.main([])
    assert stopped.value.code == 0
    assert emitted == []

    _stub_main_scan(hook_module, monkeypatch, tmp_path, count=1)
    hook_module.main([])
    assert len(emitted) == 1
    assert "unaudited finding" in emitted[0]


def _needs_attention(tmp_path):
    path = tmp_path / "Utility" / "obsidian-knowledge" / "needs-attention.md"
    return path.read_text() if path.exists() else ""


def test_alerts_once_per_finding_and_tracks_pointer_in_needs_attention(tmp_path, hook_module, monkeypatch):
    emitted = configure_vault(hook_module, monkeypatch, tmp_path)
    (tmp_path / "note.md").write_text(WEAK)
    run_stop(hook_module)
    assert len(emitted) == 1
    assert "note.md:1" in emitted[0]
    assert "synthetic-weak-password" not in emitted[0]
    assert "- [ ] `note.md`" in _needs_attention(tmp_path)

    run_stop(hook_module)
    assert len(emitted) == 1

    (tmp_path / "second.md").write_text(WEAK)
    run_stop(hook_module)
    assert len(emitted) == 2
    assert "second.md:1" in emitted[1]
    assert "note.md:1" not in emitted[1]
    tracked = _needs_attention(tmp_path)
    assert tracked.count("`note.md`") == 1
    assert "- [ ] `second.md`" in tracked

    baseline = tmp_path / ".secrets.baseline"
    payload = json.loads(baseline.read_text())
    payload["results"]["note.md"][0]["is_secret"] = False
    baseline.write_text(json.dumps(payload))
    run_stop(hook_module)
    assert len(emitted) == 2
    tracked = _needs_attention(tmp_path)
    assert "`note.md`" not in tracked
    assert "- [ ] `second.md`" in tracked


def test_needs_attention_pointer_preserves_other_sections(tmp_path, hook_module, monkeypatch):
    configure_vault(hook_module, monkeypatch, tmp_path)
    page = tmp_path / "Utility" / "obsidian-knowledge" / "needs-attention.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Needs Attention\n\n## Other\n\n- [ ] keep me\n")
    (tmp_path / "note.md").write_text(WEAK)
    run_stop(hook_module)
    text = page.read_text()
    assert text.startswith("# Needs Attention\n\n## Other\n\n- [ ] keep me\n")
    assert "- [ ] `note.md`" in text


def test_manual_mode_lists_previously_alerted_findings(tmp_path, hook_module, monkeypatch, capsys):
    emitted = configure_vault(hook_module, monkeypatch, tmp_path)
    (tmp_path / "note.md").write_text(WEAK)
    run_stop(hook_module)
    assert len(emitted) == 1
    with pytest.raises(SystemExit):
        hook_module.main(["--manual"])
    assert "note.md:1" in capsys.readouterr().out


def test_same_value_in_same_file_is_stored_once(tmp_path, hook_module):
    digest = hashlib.sha256(b"synthetic duplicate fixture").hexdigest()
    (tmp_path / "note.md").write_text(f'secret = "{digest}"\n')  # pragma: allowlist secret
    baseline = tmp_path / ".secrets.baseline"
    hook_module.run_scan(baseline, str(tmp_path), ["note.md"], ["note.md"])
    assert len(json.loads(baseline.read_text())["results"]["note.md"]) == 1


def test_baseline_lock_excludes_concurrent_scans(tmp_path, hook_module):
    with hook_module.baseline_lock(str(tmp_path)) as lock_path, open(lock_path, "a") as other:
        with pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(lock_path, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_record_alerts_tolerates_unreadable_baseline_and_caps_sample(tmp_path, hook_module):
    baseline = tmp_path / ".secrets.baseline"
    assert hook_module.record_alerts(baseline, 1) == (0, [], [])
    baseline.write_text("{not json")
    assert hook_module.record_alerts(baseline, 1) == (0, [], [])
    finding = {"type": "Secret Keyword", "line_number": 1, "is_secret": None}
    baseline.write_text(
        json.dumps(
            {"results": {"a.md": [{**finding, "hashed_secret": "1"}, {**finding, "hashed_secret": "2"}]}}
        )
    )
    count, sample, paths = hook_module.record_alerts(baseline, 1)
    assert (count, len(sample), paths) == (2, 1, ["a.md"])


def test_needs_attention_untouched_when_nothing_to_track(tmp_path, hook_module):
    page = tmp_path / "Utility" / "obsidian-knowledge" / "needs-attention.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Needs Attention\n")
    hook_module.sync_needs_attention(str(tmp_path), [])
    assert page.read_text() == "# Needs Attention\n"


def test_scan_messages_reports_findings_beyond_sample(tmp_path, hook_module):
    shown = ["note.md:1 (Synthetic)"]
    assert "more" not in hook_module.scan_messages(str(tmp_path), [], 1, shown)[0]

    message = hook_module.scan_messages(str(tmp_path), [], 5, shown)[0]
    assert "found 5 unaudited" in message
    assert "... and 4 more" in message
