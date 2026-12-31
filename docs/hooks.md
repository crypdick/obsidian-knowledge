# Hooks and vault protection

Hooks recall vault context at session start, protect registered vaults during
edits, and prompt agents to save reusable knowledge at session end.
Run [setup](index.md#installation) to register your vault: protection depends on
`~/.config/obsidian-knowledge/vaults.yaml`.

## Vault protection

The tool-call guard applies these rules:

| Target | Protection |
| --- | --- |
| `_sources/` directories | Block writes, renames, moves, and deletion of original files. Reading is allowed. |
| Files with `dg-publish: true` | Block overwrites, edits, and deletions of existing published files without human consent. New files use the publish-allowlist rule. |
| Vault paths in destructive commands | Block recognized destructive operations, including recursive removal and moves. |
| Claude and Codex native memory stores | Block modifications and redirect knowledge to the wiki. |

Codex and Claude use [i-insist](https://github.com/crypdick/i-insist) to execute
provider-owned rules. `obsidian-knowledge setup --vault /absolute/path/to/vault`
installs them; add `--skip-guards` to leave guards untouched. To reinstall
without re-running setup, run:

```bash
obsidian-knowledge install-rules --global
```

Codex and Claude session startup, resume, and compaction do not install rules or register
global hooks; only `setup` and `install-rules` do. `setup --skip-guards` leaves existing
guard installations unchanged; it neither installs nor removes protection.

The installer installs or upgrades the runner from PyPI with uv, then runs `i-insist ensure`. This registers
hooks for available harnesses and rejects explicit disable settings. Existing
runners need version 0.4.0 or later for checker-owned messages; setup upgrades older versions.
Restart and review `/hooks`, including Codex hook trust. Registration cannot
verify a running session's hook snapshot or all managed policies.

Rules live in `~/.i-insist/obsidian-knowledge.toml`; omit `--global` to install
into the current directory's tracked `.i-insist/` instead. The provider owns this file: setup atomically replaces it from the bundled
template, removing obsolete rules and prior customizations. Other providers' files
are left alone. There are no per-rule user customizations. Global and local
rules accumulate. The checker executable comes from this package, so normal
package upgrades update its policy code without copying scripts into config
directories. The bundled rule template is `hooks/i-insist.toml`.

Checkers consume i-insist events directly: paths, cwd, shell commands, and file
changes with an operation and supplied text. i-insist normalizes Write/Edit,
MultiEdit, notebooks, and apply_patch. The provider does not parse native tool
payloads or emit harness hook responses. Patch renames check both source and
destination; deletion skips content and new-filename rules. Shell checks retain their recognized-command limitations.
Targets are resolved to filesystem identity, including symlink aliases into registered vaults.
Publication checks parse complete YAML frontmatter; malformed or unreadable existing
frontmatter fails closed rather than granting write access. Edit fragments use YAML
publication values too. UTF-8 BOMs, CRLF, delimiter whitespace, and YAML `...`
closing delimiters use the same envelope recognition as note creation.
Shared preferences `ai_readonly_folders` and `ai_readonly_root_files` accept
normalized vault-relative paths, including nested paths. Folder entries protect
complete subtrees; file entries match exactly. Invalid entries fail closed.
The date-filename convention exempts periodic Journal notes (`YYYY-Y.md`,
`YYYY-MNN.md`, `YYYY-WNN.md`, and `All *.md`) consistently across guards,
doctor, and gardener.
Each checker prints JSON `null` to allow or a nonempty denial string to block.
Messages live in checker code. Policy and registry parse/read failures propagate
as checker failures; i-insist blocks and displays stderr. Missing optional policy
files retain their defaults.

The phrase `I insist` anywhere in the latest human message permits overridable calls
for that response. An explicitly authorized shell call may instead use
`HUMAN_PERMISSION_GRANTED=1`. Publish allowlists, memory routing, filename
constraints, and writing conventions set `overridable = false` and still block.
Neither providers nor agents may rewrite rules to evade a block.

This breaks compatibility with pre-0.4.0 i-insist. Coordinate the runner and provider
upgrades, rerun setup to replace old registrations, then restart the harness. Old
registration fields or checker boolean output fail closed during an incomplete upgrade.

The plugin retains its recall, capture, reflection, and secret-scanning hooks.
Its direct Codex/Claude PreToolUse registrations are replaced by i-insist.
These checks do not replace filesystem permissions or backups.

## Memory and recall

SessionStart recall hooks also run after `/clear`, in Claude and in Codex,
which reports it as SessionStart source `clear`, so the new session receives
vault and repository memory context.

The session primer gives the agent its memory location and search instructions.
Repository memory lives in `wiki/repos/<owner>/<repo>/memory/`; outside a
repository, it lives in `wiki/systems/machines/<hostname>/memory/`.
Remote owner/repository names must be portable path components, never `.` or
`..`; unsupported origins fall back to sanitized host identity. Composed memory
paths must remain inside the wiki, including when existing symlinks resolve.
Each directory contains a small `MEMORY.md` index linked to individual facts.
The primer points to `wiki/index.md` and `wiki/systems/knowledge-base/index.md`
without injecting either. Consult history before consequential choices when it
could affect the outcome. Check assumptions rather than following precedent.
Scope startup memory to non-obvious constraints relevant across that repo or
host; file other material by subject.

The memory-routing guard blocks modifications anywhere under
`~/.claude/projects/*/memory/` and `~/.codex/memories/`, including `MEMORY.md`
and individual fact files. A custom `CODEX_HOME` is respected. Vault memory
indexes remain writable. Recognized shell writes, including redirects, `tee`,
and `sed -i`, use the same rule; arbitrary script bodies remain opaque.

The decision-records guard routes decisions to the vault by blocking writes
under a `docs/decisions/` directory, unless that directory already has
Git-tracked files. Repositories that keep ADRs there stay writable.

Codex native memory runs separately from plugin recall and capture. To use this
plugin as your memory source without competing native-memory instructions,
disable Codex native memory explicitly:

```bash
codex features disable memories
```

Restart Codex afterward. This preserves existing native memory files. Plugin
setup and lifecycle hooks do not change this preference.

The primer routes permission and connection failures to
`references/access-errors.md` in the loaded `obsidian-knowledge` skill directory.
Recovery procedures load only when a failure occurs. Codex hooks run from the
installed CLI package, which does not bundle skills; use the skill path supplied
by the host rather than resolving this reference beside the hook script.

The first eligible Stop prompts for capture. Review only new material since the previous review. Another reminder
requires both a new human turn and five minutes since the last reminder.
Suppressed turns don't extend the cooldown. Without a readable transcript,
the hook prompts at most once per session.

The capture reminder routes to the `obsidian-knowledge` skill for capture policy
and operational details. If nothing qualifies, skip vault reads and searches
and give no visible response, including acknowledgments. Otherwise, search for
existing coverage before writing. Explicit retrieval requests still use search
or a direct read.

The reminder also requests low-risk repairs to verified stale instructions
encountered during the task, not a broader audit.

Do not edit a user's `CLAUDE.md` unless they explicitly request it. If they want
sessions without the plugin to find their memory, they can add:

```markdown
Agent memory is managed by the obsidian-knowledge plugin; refer to it
for memory location, read/write conventions, and session-start recall.
```

## Secret scanning

Claude's Stop hook scans Markdown notes for unaudited secrets in the background,
without blocking the conversation. Other file types are not scanned. New findings arrive on the next turn. One scan runs
per vault on this host; an overlapping Stop hook skips instead of waiting.
Manual scans wait for the lock and report synchronously.

The first scan covers eligible notes across the vault; subsequent scans hash their content and
run detectors only for pending or changed versions. The scanner checkpoints
completed batches in the host's `obsidian-knowledge/secret-scan/` cache, beside
the per-vault lock. Interrupted scans resume without repeating committed batches.
Progress binds each file's content hash to its own baseline findings. Alert
bookkeeping, baseline timestamps, and changes to another file's findings do not
invalidate it. Missing completion state, a missing baseline, or a scanner policy
change requires rescanning. Files changed during scanning, backend warnings,
and files whose detectors exceed 10 seconds remain pending; failed rescans
retain previous findings. Manual output reports pending files. Incomplete discovery
aborts updates instead of treating inaccessible files as deleted. Ask `vault-organizer` to scan the vault for
secrets, or request a full rescan of all eligible files while preserving audit
decisions. Both Claude and Codex use the skill's
[manual scan workflow](https://github.com/crypdick/obsidian-knowledge/blob/main/skills/vault-organizer/SKILL.md#secret-scans).
It replaces the standalone `/scan-secrets` command. The scanner requires uv,
which installs its dependencies automatically.

Baseline updates stage a hidden sibling file before atomic replacement. Keeping
the temporary file beside the baseline preserves same-filesystem replacement;
its dot-prefixed name keeps it out of Obsidian and note-creation watchers.

The Stop hook alerts once per finding. It records each file with unaudited
findings as a checkbox under `## Secret scan findings` in
`Utility/obsidian-knowledge/needs-attention.md` and removes the entry once every
finding in that file is audited. A manual scan lists all unaudited findings.
Known-leaked matches report the literal's position in `.secrets.known-leaked`,
never the literal itself. Git commit SHAs under `sha` or `commit` keys and hex
digests in JSON `*_id` or `*_ids` fields count as metadata, not secrets.
The audit field `sha256_utf8_read_content` is metadata only when its value is
exactly 64 hex characters. Other fields remain scanned, including a credential
beside that checksum or the same value assigned to a credential field.

Document your secrets-management convention in the vault so the agent can
follow it when findings need attention. Review findings before redacting files
or marking false positives. For a false positive in Markdown, append this
sentinel on the same line:

```markdown
Example token: fake-token <!-- pragma: allowlist secret -->
```

To review existing findings in bulk, run `detect-secrets audit` against the
vault's `.secrets.baseline`. For leaked passphrases that the scanner misses, add
one value per line to `<vault>/.secrets.known-leaked` for exact matching.

## Workflow friction

Agents must fix and verify defects introduced by or required for their task.
The session primer, shell reminder and end-of-session capture prompt also
ask about avoidable user corrections, missing capabilities and misleading
instructions, even when commands succeed. Record actionable
[papercuts](CLI.md#papercut-logs) without copying private exchanges.
The shell reminder fires every 100 shell calls.


Optional hooks normalize invalid lifecycle envelopes to empty context and contain
state-storage failures. Recall retains its empty-context fallback. Session identifiers are hashed before use in state
filenames. Protection checkers retain their separate fail-closed policy.

The parent `index.md` reminder supports Claude transcripts only. Codex does not
register that reminder; use vault-organizer for parent-index upkeep. This is
separate from search-index reconciliation performed by the indexing worker.


The private _hook dispatcher is an optional lifecycle boundary: invalid arguments
or execution failures exit successfully without a hook response; diagnostics remain
on stderr, so host retries cannot trap the session. Rejected arguments are
not accepted, translated, or forwarded. Valid JSON blocking responses still reach
the host. Protection checkers use a separate CLI and remain fail-closed.
