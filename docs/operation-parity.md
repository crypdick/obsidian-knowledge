# Which vault operations work remotely?

Use the [CLI](CLI.md#mcp-client-mode) with its configured server or call the
[MCP tools](MCP.md) directly. The local CLI can select a vault; the server
binds one vault. Use exact relative paths, not the active file, ambiguous
names or host paths. An unavailable app, denied operation or missing parameter
is an error, not permission to retry against another backend.

## Discovery is not deployment

On 2026-12-27, the installed Obsidian CLI reported 1.16.2 (installer 1.15.1).
Its help listed 95 commands, including one Templater extension. Before the
rendering changes, the backend and gateway checks covered 39 tools, but the
tested Codex connector session advertised only 15:

- `download_file`; `vault_read`, `vault_write`, `vault_patch`, `vault_append`, `vault_list`.
- `vault_frontmatter`, `vault_recent`, `vault_grep`, `vault_info`, `vault_move`, `vault_delete`.
- `vault_search`, `vault_search_status`, `vault_search_update`.

Even shared names differed: the session lacked search `path` and write
`expected_sha256`. Bounded native grep and indexed hybrid search both returned
known notes. Neither proves a client can discover templates, run a garden audit
or inspect a rendered note. Compare the **actual input schemas** in server and
gateway `tools/list` with the client's granted actions after each rollout.
Missing discovery or permission needs a different fix from missing code.

The December 23 mounted-vault audit prioritized path discovery, text windows,
content search and metadata. Those adapters shipped in 3.30.50 along with
guarded edits and graph reads; the two template tools account for the change
from 37 to 39 tools. Rendering adds two separate capabilities below. None
provides a transparent mount or runs arbitrary client scripts.

## Native command families

**Present** means the operation exists, not that every flag is forwarded.
**Equivalent** means a narrower workflow with different semantics.
**Missing** means no corresponding native operation in this API.
**Restricted** marks an intentional trust boundary. The table describes
source support, not user grants. See [MCP](MCP.md) for exact schemas.

| Obsidian command | Status | Obsidian Knowledge CLI and MCP behavior |
| --- | --- | --- |
| `vault`, `file`, `folder`, `files`, `folders` | Equivalent | `info` reports the attached vault. `stat` inspects up to 20 paths, optionally with SHA-256. `list` pages visible entries by type and glob; follow `next_offset` (up to 500 per page). |
| `read`, `create`, `append` | Present | File operations need no app. `read` returns bytes; `vault_read` returns text, `download_file` an embedded resource (6 MiB). `write` verifies bytes; replacement is explicit. `append` accepts literal text and `inline`, not heading selection. |
| `prepend`, `daily`, `daily:*`, `template:insert`, `template:read` | Equivalent | Read an exact path and use `patch` or a hash-guarded replacement. No active editor, heading insertion, daily path resolution or interactive template expansion. |
| `templates`, `templater:create-from-template` | Equivalent | `templates` lists configured names. `create-from-template` renders the offline subset with optional title, date and destination; returns the final path. Create only. |
| `move`, `rename`, `delete` | Present | `move` accepts an exact destination, respects native link settings and supports dry runs. `delete` uses app trash; permanent deletion is restricted. |
| `properties`, `property:read`, `property:set`, `property:remove` | Equivalent | `frontmatter` reads or merges one note's properties using native formatting. No vault-wide aggregation, typed setter flags or dedicated remove operation. |
| `recents`, `search`, `search:context` | Equivalent | `recent` orders by modification, not opening. `grep` returns bounded live literal matches; `rg` scans files with regex and context. Check truncation. Indexed `search` ranks hits and reports degradation; it does not execute Obsidian query syntax. |
| `backlinks`, `orphans`, `unresolved` | Present | `garden backlinks PATH` and `garden orphans` wrap native results. `garden unresolved` returns up to 20 targets per page; reuse its snapshot. No arbitrary output flags. |
| `open`, `tab:open`, `dev:screenshot`, `dev:dom`, `dev:css`, `dev:console`, `dev:errors`, `dev:mobile` | Equivalent | `preview` inspects an approved note in a temporary reading tab. `widget-test` varies synthetic viewports and themes. Neither controls arbitrary app tabs, reads global console history nor changes the app's mobile mode. |
| `aliases`, `links`, `deadends`, `outline`, `wordcount`, `tag`, `tags`, `task`, `tasks` | Missing | No native aggregation or task toggle. Client-side parsing of visible text does not reproduce app metadata or resolution. |
| `bases`, `base:*`, `bookmark`, `bookmarks`, `search:open` | Missing | No Bases query engine, bookmark editor or persistent search UI. |
| `vaults`, `tabs`, `workspace`, `diff`, `history`, `history:*` | Restricted | No other vaults, arbitrary workspace inspection or recovery history. Compare authorized downloads client-side. |
| `command`, `commands`, `hotkey`, `hotkeys`, `plugin`, `plugin:*`, `plugins`, `plugins:*`, `snippet:*`, `snippets`, `snippets:enabled`, `theme`, `theme:*`, `themes`, `reload`, `restart` | Restricted | App configuration, extensions and command execution stay with the operator. |
| `eval`, `dev:cdp`, `dev:debug`, `dev:startup`, `devtools` | Restricted | No caller-supplied app JavaScript, debugger protocol or unrestricted host diagnostics. |
| `help`, `version` | Not applicable | Inspect installed binaries on the host; discover remote schemas through MCP. |

## CLI to MCP and back

Most names map to `vault_` plus the CLI name with hyphens converted to
underscores. For example, `read-text` becomes `vault_read_text` and
`garden unresolved` becomes `vault_garden_unresolved`. CLI presentation
options such as line numbers and automatic pagination stay client-side.

- Filesystem extensions: `read-text` accepts 1–20 paths with per-path errors;
  `copy` creates a new file, `mkdir` creates parents, and `patch` validates
  disjoint edits against one original. Direct `vault_write` can create a
  blank UTF-8 Markdown note; CLI stdin, base64 and replacements reject blanks.
- Index extensions: `remember` suggests destinations without writing;
  `doctor` maps to `vault_search_doctor`. `search-status` reports persisted
  readiness. Remote `reindex` and `search-update` both queue work via
  `vault_search_update`; foreground rebuilding is local only.
- Maintenance: `papercut` appends a log record. `garden audit`, `links`,
  `index`, `questions` and `frontmatter` return exit code and streams over
  MCP; preview changes before applying them. `vault_garden_audit_page`
  adds polling and pagination. `garden links` consumes supplied evidence,
  not a fresh unresolved-link scan.
- MCP-only grants: `vault_managed_read`, `vault_managed_search` and
  `vault_managed_write` are confined alternatives, not aliases for broader
  permissions. Grant `vault_garden_move` and `vault_garden_rename` separately.
- Local only: `setup`, `init-vault-index`, `install-rules`, `index-worker` and
  the private `_hook` protocol configure or run host processes.

## Verify a widget

1. Run `widget-test` (`vault_widget_test`) on the HTML file in the isolated
   renderer. Compare light and dark themes at narrow and wide sizes
   (240–1440 × 160–1024). Use
   `inspect`, `press`, `fill`, `click` or `input` to verify a control changes
   displayed output. A missing worker is an error, not a reason to execute
   untrusted HTML inside Obsidian.
2. For an operator-approved note and HTML embed, run `preview` (`vault_preview`)
   with both paths and a reading width of 320–1600. Inspect a result before
   and after `input` or `click` (up to 12 actions per call in either tool).
   Check observed styles, text, dimensions, screenshot and interaction-time
   messages. A width constraint is not device emulation. Hidden windows,
   stale approvals or stale captures invalidate the check.
3. Verify the image reaches the actual client. Check `renderer`: only
   `app-embed` tests the installed embed renderer. A `scoped-embed` is an
   approved iframe mounted for this inspection, not proof the plugin works.
   `reading-view` inspects the note itself. Synthetic tests never verify
   native rendering.
