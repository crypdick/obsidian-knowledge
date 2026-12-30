# Obsidian Knowledge

Give Claude Code or Codex persistent memory in an Obsidian vault.
Search your notes, save reusable knowledge, and maintain indexes and links.
Use [MCP client mode](docs/CLI.md#mcp-client-mode) to share a server instead of indexing on each host.
The command-line interface (CLI) also works without an agent or the Obsidian app running.

[Documentation](https://crypdick.github.io/obsidian-knowledge/) ·
[CLI reference](docs/CLI.md) ·
[MCP server](docs/MCP.md) ·
[Contribute to the docs](docs/contributing-docs.md)

## Installation

Install [uv](https://docs.astral.sh/uv/), then run these commands with the absolute
path to an existing vault:

```bash
uv tool install obsidian-knowledge
obsidian-knowledge setup --vault /absolute/path/to/vault
obsidian-knowledge doctor --query "a phrase from one of your notes"
```

Setup registers and indexes the vault, and installs or upgrades i-insist,
registers its global harness hooks, and writes the vault guard rules. Guards
require i-insist 0.4.0 or later; setup upgrades older versions. Add
`--skip-guards` to leave guards untouched. See [guard setup](docs/hooks.md).
Setup also installs the Claude Code plugin when `claude` is on `PATH`.
Add `--skip-claude-plugin` for CLI-only or Codex use. Setup is safe to rerun.
For a large first index, add `--timeout-seconds 900`.

The CLI requires Python 3.12 or later. The uv installer selects it automatically.
Upgrade with `uv tool upgrade obsidian-knowledge`.

### Codex installation

After setup, install the plugin:

```bash
codex plugin marketplace add crypdick/obsidian-knowledge
codex plugin add obsidian-knowledge@obsidian-knowledge
```

Restart Codex and review enablement and hook trust through `/plugins` or `/hooks`.
Configure [sandbox access](docs/configuration.md#global-codex-sandbox-access)
if your sessions restrict vault writes or network connections.
For a source installation, follow the
[repository guidelines](https://github.com/crypdick/obsidian-knowledge/blob/main/AGENTS.md).

### Enable semantic search

Keyword search works without a server. For semantic ranking, install and start
[Ollama](https://ollama.com/), then run:

```bash
ollama pull bge-m3
obsidian-knowledge reindex --timeout-seconds 300
```

See [search troubleshooting](docs/CLI.md#search-health-and-network-access) if
results report degraded ranking.

## Usage

Search from the terminal:

```bash
obsidian-knowledge search "topic or phrase"
obsidian-knowledge search "topic or phrase" --explain
```

Use [search modes](docs/CLI.md#choose-and-explain-a-search) to compare
keyword, vector and hybrid results. `--explain` shows matching passages,
ranking signals and retrieval times.

Or ask your agent to use a skill:

| Skill | Example request | Result |
| --- | --- | --- |
| `obsidian-knowledge` | "Find my notes on this project." or "Remember this decision." | Search and maintain vault notes, preserve conversation outcomes, and record papercuts. |
| `vault-organizer` | "Organize my vault and fix broken links." | Check structure, filenames and links; maintain optional overviews. |
| `knowledge-curator` | "Review our repo memory for misplaced or outdated decisions." | Check scope and evidence, reconcile stale guidance and preserve rationale. |

Vault organization requires the Obsidian CLI. In Obsidian, enable
**Settings > General > Command line interface**, **Use [[Wikilinks]]**, and
**Automatically update internal links**. Put naming conventions in your vault's
`CLAUDE.md` and configure [managed zones](docs/configuration.md#shared-preferences-and-host-locations).
Maintenance tools ship in the CLI: run `obsidian-knowledge garden --help`.
See [vault maintenance](docs/CLI.md#vault-maintenance) for audit and repair commands.

Hooks provide session recall, selective memory capture, vault protection, and
secret scanning. Direct overwrites, edits, and deletions of existing published
notes require human approval. See [hooks and vault protection](docs/hooks.md) for their
behavior and limits. Setup regenerates provider-owned rule registrations; checkers
own denial messages, and evaluation failures block the operation.

## Keep notes searchable

Run `obsidian-knowledge reindex --timeout-seconds 300` after changing notes.
The CLI has no file watcher. For scheduled indexing and other settings, see
[configuration](docs/configuration.md).

## Development

Read the [design conventions](https://github.com/crypdick/obsidian-knowledge/blob/main/CONVENTIONS.md),
[architecture](docs/ARCHITECTURE.md), and [quality checks](docs/QUALITY.md).

`pyproject.toml` owns the release version. Ordinary commits need no version edit;
after CI passes on `main`, release automation chooses the next available patch
version and publishes to PyPI. To choose a manual version, run
`uv version --bump minor` (or `major` or `patch`) and commit `pyproject.toml` and
`uv.lock`. CI preserves versions above the published version and synchronizes
plugin manifests and the packaged Codex copy. Generated manifests must agree
with each other; they can lag an intentional package bump until release runs.

## License

MIT
