# MCP server

Expose vault search, editing, discovery, index maintenance, and binary downloads over Streamable HTTP:

```bash
obsidian-knowledge-mcp --vault /absolute/path/to/vault
```

The endpoint is `http://127.0.0.1:8000/mcp`. The server uses stateless requests
and JSON responses. Set `--host` and `--port` to change the listener. Without
`--vault`, it uses the CLI's registered-vault selection rules.

For a listener reached through a private hostname, explicitly trust its Host
header while preserving DNS rebinding protection:

```bash
obsidian-knowledge-mcp --vault /absolute/path/to/vault \
  --host 0.0.0.0 --allowed-host 'vault-server:*'
```

`--allowed-host` is repeatable. It adds trusted Host headers, not browser
origins; browser cross-origin access is not enabled.

## Authentication

The default loopback listener has no authentication. To require a bearer token,
set `OBSIDIAN_KNOWLEDGE_MCP_TOKEN` in the server environment. Clients must send
`Authorization: Bearer <token>` for every request, including discovery.
Keep tokens outside tracked files. Use TLS or a trusted private transport when
sending a token across a network. Tunnel provisioning is separate from this server.

## Tools

MCP supports the [CLI's vault operations](CLI.md#commands) against one fixed vault.
Host setup, preferences initialization, guard installation, lifecycle hooks,
and running the index worker stay CLI-only. MCP queues indexing rather than
running a foreground rebuild. Local reads stream bytes to stdout; MCP delivers
binary files as embedded resources.


- `vault_search(query, top_k=None, all_paths=False, path=None, similar=False, mode=None, explain=False)` returns a structured search
  report with `mode`, `degraded_reason`, `warnings`, and scored `hits`. `top_k` must be
  positive. `path` limits retrieval and hidden counts to a vault-relative directory
  and its subdirectories. `all_paths` bypasses the digest filter, not `path` or index exclusions.
  Use [search modes](CLI.md#choose-and-explain-a-search) `auto` (default),
  `keyword`, `vector` or `hybrid`, or omit `mode` for a similar-note query.
  Pass `explain=True` for [diagnostics](CLI.md#json-search-output), including
  candidate saturation and retrieval timings. Hits can include up to five
  matching excerpts even without diagnostics.
  With `similar=True`, pass an indexed vault-relative Markdown note as `query`.
  For example, `obsidian-knowledge search --similar wiki/orchid.md --path wiki`
  finds related notes without contacting the embedding service. The seed can
  be outside the result directory. Digest rules apply to both seed and results
  unless overridden. Mode `similar` compares the normalized mean of the seed's
  chunk vectors to each candidate's closest chunk, excludes the seed, and
  applies path weights. Missing or stale vectors raise an error rather than
  searching for the filename. The keyword fallback below applies to text queries.
  An empty keyword result reports `outside_digest_matches`, the number of other
  indexed notes that match; retry with `all_paths=True` to see them.
  Queries never launch repairs or wait for indexing. In automatic mode, missing vectors or slow
  semantic retrieval return committed keyword results with an explicit degraded
  reason. Active indexing does not disable hybrid retrieval: searches use the
  last committed SQLite snapshot without acquiring the application writer lock.
  Run the separate [index worker](CLI.md#settled-file-indexing-worker).
- `vault_remember(memory, top_k=None, all_paths=False)` returns the same ranked
  search report as candidate homes for a memory. It does not save anything.
- `vault_search_doctor(queries=None, top_k=3, digest_only=False)` runs live
  known-hit checks, as `doctor` does. Returns `passed` and a text `report`
  without host vault and cache locations. An absent index is a tool error.
- `vault_papercut(description, repository="")` appends to the specified
  `owner/repo` log or the global log. Remote callers have no working directory
  on the server; the log records the bound vault as the working directory.
- `vault_read(path)` returns UTF-8 file content.
- `vault_read_text(paths, start_line=None, end_line=None, tail=None)` reads visible
  UTF-8 files in argument order. Pass 1–20 paths. Use an inclusive one-based
  line range or the last `tail` lines (1–1000), not both. Each entry returns
  `path`, `text`, the actual `start_line` (null when empty), `next_line`
  (null when no more lines follow), `truncated` (prefix or suffix omitted)
  and `error`. LF and CRLF are preserved. Resume at `next_line`. Windows
  contain at most 1000 lines and 128 KiB per path. A single longer line or
  scanning past 16 MiB reports a per-path error. Missing, binary or invalid
  files don't discard other results.
- `vault_stat(paths, sha256=False)` reports 1–20 visible paths in order with
  `kind` (file, directory, missing or error), `size_bytes`, `mtime_ms`, optional
  whole-file `sha256` and per-entry `error`. Use the full digest for guarded edits.
- `vault_rg(pattern, paths=None, fixed_strings=False, ignore_case=False, include=None,
  exclude=None, context=0, files_with_matches=False, count=False, max_results=100,
  max_per_file=100)` scans visible UTF-8 text directly. It uses Rust regex
  (no lookaround or backreferences), not a shell, Obsidian or the index.
  Search up to 100 files or directory roots, defaulting to the vault. Patterns
  take 1–4096 characters. Globs follow `vault_list` relative to each root or
  the basename for an explicit file. Duplicate files count once. `matches`
  contain `path`, one-based `line`, `text`, `before` and `after` (0–10 lines
  each). Choose `files_with_matches` for `files` or `count` for per-file
  `counts` of matching lines. Both numeric result limits take 1–500. The
  total limit counts files in these two modes and lines otherwise. Binary
  and invalid UTF-8 files are skipped. Check `truncated` and
  `skipped_large_files`: results can be incomplete due to count limits,
  files over 6 MiB, the 1 MiB response budget or the search deadline.
- `vault_templates()` returns `{"templates": [...]}` with the configured names.
- `vault_create_from_template(template, title=None, date=None, path=None)`
  renders a [note template](configuration.md#note-templates) without opening
  Obsidian. Use a listed name, an optional title and a `YYYY-MM-DD` date.
  An explicit vault-relative path overrides the template's destination.
  Returns the verified final `path` and `index`. Existing files are never replaced.
- `vault_mkdir(path)` ensures a visible directory exists, including parents.
- `vault_copy(from_path, to_path)` copies a visible regular file, including
  empty and binary files, without applying creation defaults or rewriting
  links. Creates parents, rejects an existing destination, verifies bytes
  and notifies the index worker.
- `vault_append(path, content, inline=False)` atomically appends literal UTF-8
  content to an existing file without a running app. Adds one leading newline
  unless `inline=True`; backslash escapes remain literal. Empty content is
  rejected. Existing bytes and access ownership are preserved through the
  verified writer. Hidden paths, `_sources`, dependency directories, sync
  conflicts, and symlinks are rejected, as for app tool paths. Returns an
  `index` result; see [indexing after writes](#indexing-after-writes).
- `download_file(path)` delivers original bytes as an embedded MCP binary
  resource, with filename, MIME type, byte count, and SHA-256 in structured
  metadata. Files above 6 MiB are rejected before encoding; the file reader
  reads at most the limit plus one byte. Empty files are supported. Unknown
  MIME types use `application/octet-stream`.
- `vault_write(path, content, replace=False, encoding="utf-8", expected_sha256=None)` atomically writes
  content and verifies final bytes. Pass `encoding="base64"` and standard
  base64 content to write exact binary bytes. The result includes the
  vault-relative path, success status, and `index` result
  (see [indexing after writes](#indexing-after-writes)).
  `content` is required. Pass `content=""` to create a blank UTF-8 Markdown
  note with `replace=False`; whitespace such as a single newline is preserved.
  Blank input is rejected for other file types, base64 and `replace=True`.
  Existing files require `replace=True`. A lowercase `expected_sha256` requires `replace=True` and a
  matching existing file. Parent directories are created as needed. New Markdown notes
  apply the declarative [configured creation defaults](configuration.md#note-creation)
  before writing; replacements never rerun them. No running app is required.
  Replacements preserve the existing UID, GID and permission bits on the
  temporary inode before publication. If ownership cannot be preserved, the
  write fails and leaves the original file intact. New files use the writer's
  identity and the destination directory's group inheritance; shared-vault
  operators must configure those permissions rather than relying on a package
  default group. This does not copy extended ACLs or other extended attributes.
- `vault_patch(path, old_str=None, new_str=None, expected_sha256=None, edits=None)`
  replaces exactly one occurrence of `old_str` in a UTF-8 file, including
  frontmatter. Instead of `old_str` and `new_str`, pass `edits`, a nonempty
  list of objects with these two fields. All matches must be unique and
  disjoint in the original text. Validation precedes a single publication. Empty,
  missing, and ambiguous matches (including overlaps) are rejected. Untouched
  bytes, line endings, and file permissions are preserved. An optional lowercase
  SHA-256 of the original file rejects stale edits. The original bytes are
  checked again immediately before replacement; blank output is rejected.
  Returns the path, status, and `index` result like `vault_write`.
- `vault_list(path="", recursive=False, depth=3, pattern=None, entry_type=None,
  include=None, exclude=None, limit=100, offset=0)` returns `entries` and `next_offset`. Entries contain vault-relative
  `path`, `name`, `is_directory`, `mtime_ms`, and `size_bytes` (null for directories).
  Nonrecursive listings return immediate children; recursive depth counts those
  children as level one and must be between 1 and 10. Pages contain at most
  `limit` matching entries (1–500). Pass `next_offset` as the next request's
  `offset`; null means the last page. Ordering is sorted depth-first. Vault
  changes between calls can shift pages. Optional case-sensitive `fnmatch`
  patterns match paths relative to the requested directory; `*` also matches
  `/`. Set `entry_type` to `file` or `directory`. If supplied, at least one
  `include` glob must match in addition to any `pattern`, and any `exclude`
  match wins. Each glob list accepts up to 100 patterns of up to 4096
  characters. Filtering does not prune directories. Hidden paths, `node_modules`,
  `venv`, `__pycache__`, `_sources`, sync-conflict paths, and symlinks are excluded; directly requesting
  an excluded directory is rejected. Files of all formats can be listed.
- `vault_search_status()` returns `index_exists`, `indexed_files`,
  `vector_index_ready`, `degraded_reason`, and [`freshness`](CLI.md#index-freshness)
  (worker, last scan, queue lag and warnings). Vector readiness checks persisted
  schema and embedding settings, not endpoint availability. Missing or unreadable indexes report a reason without creating
  or repairing the index.
- `vault_search_update(force=False, paths=None)` durably queues reconciliation
  of the fixed vault. Set `force=True` for a new generation or pass a list of
  vault-relative `paths` for selected updates; do not request both. Returns
  `status="queued"` without waiting for the worker. Repeated requests coalesce.

Paths are relative to the server's fixed vault. Absolute paths and symlink or
parent-directory escapes are rejected. These tools share the CLI's file
safeguards. Agent lifecycle hooks do not run on MCP calls. Gardener tools
apply the same managed-zone policy as their CLI counterparts.
The additional app tools below use the official Obsidian CLI.

Writes, template creations, patches, appends, copies and directory creation serialize within one server, including when a client cancels
while its write thread is still running. Guarded write, patch and append baseline checks detect edits
before replacement but cannot guarantee atomic comparison and replacement
against external editors or sync processes.

Search uses a bounded CLI subprocess and read-only SQLite connections. Cancellation
kills and reaps the subprocess. Refresh and writes enqueue durable work instead
of launching indexing subprocesses. Searches still serialize within one server;
search, memory lookup and doctor share one slot. Each request has the configured
search TTL (minimum one second) plus five seconds for queueing and execution
combined. Expired requests leave the queue without launching a subprocess.
`vault_search_status` reads persisted metadata without waiting for this slot.

### Keep search warm

Set `OBSIDIAN_KNOWLEDGE_WARM_SEARCH=1` on the MCP server and restart it to
reuse one isolated search process per server. The first request starts it.
After 30 idle minutes it releases all memory; cancellation or a crash also
discards it. A subsequent request starts a new child. The same one-query slot
and deadlines apply. Doctor still runs separately. Unset the variable and
restart for per-request processes.

The child reloads settings, active generation, filters and text on each request.
It mirrors only sqlite-vec storage in RAM, up to 512 MiB of vector blocks
plus SQLite metadata and runtime overhead. Keyword requests skip loading it.
Normal edits patch changed vector slots without reloading other vectors.
Generation switches, schema or model changes, and commits without identifiable
slot changes trigger a full reload. If the
index changes during preparation, exceeds the limit, or has an unsupported
layout, search uses the on-disk vectors. The first query after invalidation
may take longer. With `explain=True`, `cache_fill`, `cache_update`, `cache_hit` or `cache_disk`
reports preparation time outside the engine total. Cache reuse does not
change ANN eligibility, the ranking algorithm or visibility rules.

### Indexing after writes

`vault_write`, `vault_create_from_template`, `vault_patch`, `vault_append`, `vault_copy`, `vault_delete`, and `vault_move`
return `index="queued"` after notifying the worker. Notification failure returns
`deferred to next scan: REASON` without failing the completed mutation. Renames
queue both paths; deletion removes old entries after processing. Watchers and
periodic reconciliation discover app changes and rewritten backlinks. See
[settled-file indexing](CLI.md#settled-file-indexing-worker) for deployment,
quiet periods, cancellation, rebuild generations, and retry behavior.

## App-backed tools

These six tools delegate to the official Obsidian CLI connected to a running
app. They are always discoverable; calls fail with an actionable error if the
CLI or app is unavailable. The original tools above remain usable without the app.

- `vault_frontmatter(path, updates=None)` reads native properties. A nonempty
  `updates` object merges fields through Obsidian's `processFrontMatter` API.
  Native YAML formatting and property types apply; this is not a byte-preserving
  edit. No timestamps or agent attribution are added by the adapter.
- `vault_recent(n=10, path_filter="")` returns up to 500 visible Markdown notes
  by app modification time, newest first, with paths breaking ties. Reports
  include note paths, modification times, sizes, and whether more notes exist.
- `vault_grep(query, path_filter="", max_results=20)` searches live app content
  for literal text and returns bounded matching lines, without our search index.
  `max_results` must be between 1 and 500. The report indicates possible
  truncation, including native search's file limit.
- `vault_info()` returns native information about the fixed vault.
- `vault_delete(path)` uses Obsidian's trash behavior. The adapter exposes no
  permanent-delete option. Returns an `index` result.
- `vault_move(from_path, to_path, dry_run=False)` delegates moving and link
  updates to Obsidian. Link updates follow the app's automatic-update setting.
  An existing destination is rejected, rechecked inside the shared mutation
  lock before invoking Obsidian. External app activity is not covered by that
  lock. `dry_run=True` checks the source through
  native file info and reports the destination without moving; it does not
  simulate link rewrites. A completed move returns an `index` result.

App tool paths reject hidden paths, `_sources`, dependency directories,
sync conflicts, and symlinks. Folder filters use the same confinement rules.
App tools do not run agent hooks or apply managed-zone or published-note policy;
native automatic link updates follow Obsidian's behavior.

### Native CLI configuration

Set `OBSIDIAN_KNOWLEDGE_OBSIDIAN_CLI` to the official CLI executable (default:
`obsidian`) and `OBSIDIAN_KNOWLEDGE_OBSIDIAN_VAULT` to its vault name (default:
the filesystem vault directory's name). Clients cannot change either value.
Avoid a desktop launcher that discards stdout; use the supported CLI binary.

The adapter checks the native vault path with `samefile` against the configured
filesystem root before calls. With separate containers, the native app path
must also be visible in the MCP container and point to that same directory.
A read-only bind mount at the path reported by the app lets you keep the MCP
vault root unchanged.

The subprocess inherits the configured app runtime environment. On Linux,
`XDG_RUNTIME_DIR` and UID must let it reach the running app's CLI socket. Keep
that socket private to the trusted MCP container: a read-only socket mount does
not restrict commands a process with socket access could request. MCP handlers
expose fixed operations rather than an arbitrary command or JavaScript tool.

If the app replaces its runtime directory at startup, a bind mount of that
directory or its socket can keep pointing to the old inode after a restart.
Expose the socket through a stable private directory or a local socket proxy
that reconnects by path. Restart the app and call `vault_info` without
restarting the MCP server to verify the connection recovers.

Each CLI invocation uses the configured search deadline (at least one second)
and caps stdout and stderr at 6 MiB each. Timeout, cancellation, and oversized
output kill and reap its subprocess. Read-only native operations do not acquire
the mutation lock. Native mutations share the existing
thread-held write lock; cancelling an MCP request can leave its worker running
until the native CLI wait finishes. Killing that client cannot cancel work
already dispatched to the app: verify note state before retrying a failed
mutation. Native operations retain the app's semantics, including its formatting and link handling, rather than the verified
filesystem writer's guarantees.

## Rendered previews

Both tools return an MCP PNG image alongside structured results, not a
server path. See [operation parity](operation-parity.md) for the differences
between the installed app, CLI, server and connector.

- `vault_widget_test(path, theme="light", width=800, height=600, actions=None)`
  renders one visible HTML fragment in a [networkless worker](widget-test.md).
  Use this first, including for new or changed code.
- `vault_preview(path, widget=None, width=800, actions=None)` opens an
  operator-approved Markdown file in a temporary native reading tab. It
  captures the visible note or an explicitly targeted embedded HTML path,
  then closes the tab and restores the previous tab if still in control.
  Width constrains the reading pane (320–1600 CSS pixels); check actual
  dimensions, which depend on the app window, theme and margins.

For example, compare an output before and after moving a slider:

```bash
obsidian-knowledge preview wiki/demo.md --widget wiki/demo.html --width 420 \
  --actions '[{"action":"inspect","selector":"output"},
              {"action":"input","selector":"#slider","value":"4"},
              {"action":"inspect","selector":"output"}]'
```

Up to 12 steps take a CSS selector (128 characters max) and optional string
value (256 characters max). `inspect` reads the first match. Only a targeted
widget accepts `click` on a button, checkbox or radio and `input` on a
range, number, text field, select or textarea. The report includes
observations, computed styles, theme, final text (4096 characters) and up
to 20 iframe messages during interaction. It does not expose global console
history or capture startup errors. The crop excludes a six-pixel paint
marker strip. Hidden windows, changed targets, stale pixels, missing
embeds, non-default zoom and images above 3 MB fail the check.

Check `renderer`. With JS Engine disabled, `scoped-embed` temporarily mounts
only the selected reviewed fragment in the note's actual embed card.
`app-embed` observes an iframe produced by the app's embed integration.
`reading-view` reports the note, not an iframe. None enables plugins.

### Native preview approval

Disabled by default. Use a dedicated, visible desktop with no unrelated UI,
untrusted plugins or concurrent writers. **Not a sandbox:** the app renders
Markdown, and same-origin HTML can access the host. Review the entire note
and all its dependencies as trusted code. Keep global script execution
disabled on shared vaults. For an authenticated, trusted preview instance,
set `OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES` on the server to a small JSON object
mapping exact vault-relative paths to reviewed lowercase SHA-256 digests.
Include the Markdown file and each embedded HTML file. Non-HTML embeds are
unsupported. Limit previews to 20 embeds and 1 MiB per file. Do not generate approvals automatically from writable content
or accept them as request arguments. Changed bytes require fresh review.
The app checks hashes before opening; these checks cannot isolate concurrent
sync changes or constrain what trusted scripts do. Remove the setting when
done. Never expose arbitrary app eval or CDP to vault clients.

## Gardener tools

The fixed maintenance commands below use the same [vault maintenance](CLI.md#vault-maintenance) code and
policy as `obsidian-knowledge garden`. Each returns `exit_code`, `stdout`,
and `stderr`; inspect the exit code for operation failures or review findings.
Preview is the default. Set `apply=True` to publish supported repairs.

- `vault_garden_audit()` reports structure and convention findings.
- `vault_garden_audit_page(offset=0, limit=100, snapshot="")` pages the same
  report. If status is `running`, pass its snapshot and next offset to check
  again. A ready snapshot can be paged without rescanning. Both audit tools
  have a four-minute process deadline independent of search.
- `vault_garden_links(unresolved, include_stubs=False, output_format="tsv", apply=False)`
  reads unresolved-link objects and classifies candidate recoveries. Set
  `output_format="json"` for JSON output.
- `vault_garden_index(path, review, apply=False)` renders reviewed entries
  into a managed `index.md`. Pass the same JSON object as the CLI accepts.
- `vault_garden_questions(report=False, timestamp=None, apply=False)` lists
  question callouts or renders the standard report. An optional ISO timestamp
  must include a timezone offset.
- `vault_garden_frontmatter(paths)` reports possible stacked frontmatter
  and never changes files.

For scoped clients, `vault_managed_read` rejects protected paths and symlinks.
`vault_managed_search` accepts the same optional `path` as `vault_search` and applies the same path restrictions to every search hit,
including with `all_paths=true`, and omits hidden hit counts and diagnostics.
`vault_managed_write` additionally requires Markdown in zones explicitly
allowed by the vault's `.claude/obsidian-knowledge.yaml`. Grant these tools
without the unrestricted file tooling. `vault_garden_unresolved`,
`vault_garden_orphans`, and `vault_garden_backlinks` expose native evidence.
`vault_garden_rename` and `vault_garden_move` perform native link-updating
operations and should be granted separately.

## Binary file delivery

`download_file` works for arbitrary file formats without extracting, converting,
or decoding their contents. The resource contains a base64 `blob`; it is a
binary MCP content block, not base64 dumped into a text message. The
`obsidian-vault:///...` URI identifies the embedded resource and is not a public
download URL. The client already receives the bytes in the tool response;
this server does not expose a separate `resources/read` endpoint for that URI.

The client chooses where and how to save the file. No destination filesystem
path is sent to the server. Client support for turning this resource into an
attachment or an analysis-workspace file varies and must be tested on the
intended client. HTTP MCP tests verify byte recovery, not ChatGPT workspace
materialization. After installing the new version, restart a running MCP
server and refresh the client's tool discovery before trying `download_file`.

Base64 increases payload size by roughly one third. The raw-byte ceiling bounds
server memory use; individual clients or transports may impose lower response
limits. The tool rejects oversized files instead of truncating them.

## Observe search latency

When embedding the server, pass a nonblocking callback as
`create_server(..., search_observer=callback)`. On completed searches it receives
a dictionary of milliseconds: queue wait, `process_overhead` (request duration inside the slot
minus engine and mirror preparation time), available retrieval stages and the engine total by mode
(or `fallback` for degraded searches). Stages can overlap. Measure failed requests
and end-to-end latency at the transport. The callback gets no text, paths or
error strings. Exceptions in the callback do not affect results. Clients still
have to request diagnostics explicitly.
