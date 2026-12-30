# CLI reference

Most commands work without Obsidian running. The [app-backed commands](#app-backed-commands) and native [link diagnostics](#vault-maintenance) require the app. Start with the
[installation instructions](index.md#installation).

## First run

Use an existing vault directory:

```bash
obsidian-knowledge setup --vault /absolute/path/to/vault --skip-claude-plugin
obsidian-knowledge doctor --query "a phrase from an existing note"
```

Setup registers and indexes an existing vault, and installs or upgrades
i-insist, registers its global harness hooks, and writes the vault guard rules.
Add `--skip-guards` to leave existing guards unchanged. See [guard setup](hooks.md).
Omit `--skip-claude-plugin` to
install the Claude plugin when `claude` is on `PATH`. Rerun setup after fixing
an error; completed steps are not rolled back. Its default deadline is
300 seconds. Increase it with `--timeout-seconds 900` for a large vault.

Vault commands, including `garden`, accept `--vault`. After setup, no environment
variables or vault flags are needed: commands select the registered vault
containing the working directory, then the first registered vault. Commands
require an explicit or registered vault. Malformed registries and missing
selected vaults are errors.

## MCP client mode

Default: local. To use one trusted [Streamable HTTP server](MCP.md) globally,
create `client.yaml` beside the host registry (normally
`~/.config/obsidian-knowledge/client.yaml`). A remote-only client needs no
local vault, embeddings or setup. Override the file location with
`OBSIDIAN_KNOWLEDGE_CLIENT_CONFIG`.

```yaml
url: https://knowledge.example.org/mcp
token_file: ~/.config/obsidian-knowledge/mcp-token
```

Keep the raw bearer token in a private file (mode 0600), never in the URL or
shared configuration. Omit `token_file` only for a server without bearer auth.
HTTP is limited to loopback. Requests go directly to the configured URL without
environment proxies. Client mode precedes host writer delegation. Errors never
fall back to local storage; after a lost response, check whether a write landed
before retrying. Remove `client.yaml` to return to local defaults.

- Use `obsidian-knowledge --local search-status` to bypass client mode once.
  Explicit `--vault` requires `--local`; clients cannot select server paths.
- Search, memory suggestions, diagnostics, vault files, native operations,
  papercuts and gardener commands use the corresponding MCP tools.
  Remote `read` uses checksum-verified `download_file` (6 MiB limit).
  Remote `reindex` queues `vault_search_update`; it never waits for indexing.
  For scoped searches, guarded writes, multi-edit patches and listing filters,
  the client checks discovery before calling. If the server lacks a requested
  parameter, the client names it and stops. Upgrade the server before retrying.
- Setup, preference initialization, rule installation, hooks and `index-worker`
  are host operations. The MCP server always runs its query subprocesses locally.

## Commands

Use these commands to configure, search, and maintain the vault:

| Command | Behavior |
| --- | --- |
| `setup --vault PATH` | Register and index; install the Claude plugin unless skipped. Installs global guards unless `--skip-guards`. |
| `init-vault-index` | Create the shared `config.yaml` preferences and its parent directory, or append search defaults to an existing mapping. An existing `vault_index` section is left unchanged. |
| `read PATH` | Write the file's exact bytes to stdout. `PATH` must be vault-relative. |
| `read-text PATH... [--lines START:END]` | Read UTF-8 windows with continuation and per-path errors. Use `--tail N` instead of a line range for the end of each file. |
| `stat PATH... [--sha256]` | Inspect exact paths, including missing entries, file size, modification time and optional full-file digest. |
| `rg PATTERN [PATH...]` | Match visible text files directly, including JSON and CSV. Neither the search index nor Obsidian is needed. |
| `templates` | List note template names as JSON. |
| `create-from-template TEMPLATE [--title TITLE] [--date YYYY-MM-DD] [--path PATH]` | Render one new note and print only its final vault-relative filename. Never replaces an existing note. |
| `mkdir PATH` | Create a visible directory and missing parents. An existing directory is a success. |
| `copy SOURCE DESTINATION` | Copy a visible file byte for byte. Never overwrite an existing destination or initialize Markdown metadata. |
| `write PATH [--replace] [--expected-sha256 SHA]` | Read stdin, apply opt-in [configured creation defaults](configuration.md#note-creation) to new Markdown files, then atomically write and verify bytes. Reject blank input, path escapes, and existing files unless you pass `--replace`. With `--replace`, pass the original digest to reject a stale or missing file. Then [indexes the written note](#index-on-write). |
| `patch PATH OLD NEW [--expected-sha256 SHA]` | Replace exactly one literal text match and preserve other bytes. Use `--edits-json JSON` instead of `OLD NEW` for multiple changes against the same original. The optional SHA-256 rejects stale edits. |
| `append PATH [--inline]` | Append literal UTF-8 from stdin to an existing visible file. Adds a leading newline unless you pass `--inline`. |
| `list [PATH] [--recursive] [--depth N] [--pattern GLOB] [--limit N] [--offset N]` | List visible files and folders in a bounded page; defaults to the vault root. |
| `search-status` | Report readiness and [freshness](#index-freshness) without scanning notes or probing embeddings. |
| `search-update [--force \| --path PATH]` | Queue reconciliation, a new generation, or selected path updates for the worker, even when it is offline. Repeat `--path` to queue multiple paths. |
| `reindex [--force] [--path PATH] [--timeout-seconds N]` | Queue coalesced work when the worker runs (`--force` requests a new generation). Otherwise, drain the same queue and generation lifecycle in the foreground, with progress on interactive stderr. Index changed files and remove stale index entries. Keyword-only indexes receive a replacement vector generation when embeddings return. `--force` reprocesses unchanged files too. `--path` (repeatable) updates only the named vault-relative files or folders: notes present are indexed, and entries at or under a path that no longer exists (or is now excluded) are removed, so passing both the old and new path records a move without re-embedding. It exits 3 when the index is not ready, the embedder is unavailable, or another index operation holds the lock. Does not delete vault notes. |
| `index-worker [--quiet-seconds N] [--scan-seconds N]` | Watch edits, coalesce work, cancel superseded indexing, and reconcile periodically. Defaults: 30 and 3600 seconds. |
| `search QUERY [--mode MODE] [--explain] [--path DIR] [--top-k N] [--all] [--json]` | Print ranked paths and snippets, or a JSON search report. `--all` bypasses the digest filter, not the indexing exclusions. |
| `search --similar NOTE [--explain] [--path DIR] [--top-k N] [--all] [--json]` | Find related notes using [cached vectors](MCP.md#tools). Pass a vault-relative Markdown path. Requires a ready vector index, not a live embedding service. |
| `remember TEXT [--top-k N] [--all]` | Print scored candidate homes; does not save the memory. |
| `papercut DESCRIPTION` | Append avoidable or fixable workflow friction to the repository's vault log, or the global log if no repository is identified. |
| `doctor [--query TEXT] [--top-k N] [--digest-only]` | Report index rows, semantic availability, and sample retrieval results. Repeat `--query` for multiple checks. |
| `garden OPERATION [--vault PATH]` | Audit vault structure and conventions, recover links, edit reviewed indexes, report questions, or repair frontmatter. See [vault maintenance](#vault-maintenance). |
| `_hook EVENT [--kind KIND]` | Private JSON-on-stdin interface for host hook manifests. |

`PATH`, `QUERY`, `TEXT`, `DESCRIPTION`, `EVENT`, and `KIND` are placeholders for
command arguments. Replace `N` with a numeric value. Square brackets mark
optional arguments; omit the brackets when running a command.

`--top-k` must be positive. `read` does not load the embedding stack; `write`
does not request embeddings after a write.
For literal Markdown containing backticks, dollar signs, or wikilinks, use a
quoted heredoc delimiter:

```bash
obsidian-knowledge write wiki/example.md <<'NOTE'
# Example

Literal `code`, $variables, and [[wikilinks]].
NOTE
obsidian-knowledge read wiki/example.md
obsidian-knowledge reindex --timeout-seconds 300
```

`patch`, `append`, `list`, `search-status`, and `search-update`
return JSON with the same fields as their [MCP counterparts](MCP.md#tools).
Use `read PATH > OUTPUT` to save an attachment byte for byte. The MCP download
size cap does not apply to local reads.

## Create a note from a template

Use a name returned by `templates`. For example, with the
[example catalog](configuration.md#note-templates):

```bash
obsidian-knowledge templates
obsidian-knowledge create-from-template daily --date 2028-02-29
# Journal/Daily/2028-02-29.md
obsidian-knowledge create-from-template quick-note --title "Travel plans"
```

The date sets the template clock, not the file creation timestamp. Supply
`--title` for a title prompt. If a template does not set a filename, provide
`--title` or `--path`. An explicit path overrides a scripted move. A missing
`.md` suffix is added. Failures do not print a success path.

## Inspect and edit files without an index

Choose `search` for ranked recall, `grep` for a live literal search through the app,
or `rg` for regex over visible files. These examples work in both local and
MCP client mode:

```bash
obsidian-knowledge list wiki --recursive --type file --include '*.md' --exclude 'archive/*' --all-pages --paths-only
obsidian-knowledge rg -i -g '*.md' -C 2 'orchid|greenhouse' wiki
obsidian-knowledge read-text wiki/a.md wiki/b.md --lines 10:40 --number
obsidian-knowledge read-text wiki/a.md --tail 20
obsidian-knowledge stat wiki/a.md --sha256
obsidian-knowledge patch wiki/a.md --edits-json '[{"old_str":"alpha","new_str":"one"},{"old_str":"beta","new_str":"two"}]'
```

- `list` accepts `--type file` or `--type directory`. `--all-pages` prints one
  JSON object per page. `--paths-only` prints newline-separated paths;
  `--null` prints NUL-terminated paths for scripts. Without `--all-pages`,
  path output covers the requested page only. Both `list` and `rg` accept
  repeatable `--include` and `--exclude` globs.
- `rg` returns JSON with one-based line numbers. Use `-F` for literal text,
  `-i` to ignore case, `-g` for an include glob, `-C N` for context, `-l`
  for matching paths, or `-c` to count matching lines per file. Bound results
  with `--max-results` and `--max-per-file` (`-m`). Check `truncated` before
  treating results as complete. This is not a pass-through to a shell command.
- `read-text` and `stat` return JSON entries in argument order. Check each
  entry for errors. Ranges are one-based and inclusive. Resume with
  `--lines START:` using `next_line`. `--number` prints `path:line:text` instead
  of JSON and exits 1 if any file failed. Use `read` for exact bytes.
- Before changing a file, use the digest from `stat --sha256` with
  `write --replace --expected-sha256 SHA` or `patch --expected-sha256 SHA`.
  Never compute a file digest from just a line range.

See [MCP file contracts](MCP.md#tools) for visibility, paging, scan and byte limits.

## App-backed commands

These commands use the [official Obsidian CLI](MCP.md#native-cli-configuration)
with the same path checks and JSON results as the [MCP app tools](MCP.md#app-backed-tools).

| Command | Behavior |
| --- | --- |
| `frontmatter PATH [--updates JSON]` | Read native properties or merge fields from a JSON object. |
| `recent [--n N] [--path-filter FOLDER]` | List recently modified Markdown notes. |
| `grep QUERY [--path-filter FOLDER] [--max-results N]` | Find literal text in live notes without the search index. |
| `info` | Report native vault information. |
| `preview PATH [--widget HTML] [--width N] [--actions JSON]` | Inspect a reviewed note in a temporary [Obsidian reading tab](MCP.md#rendered-previews). |
| `widget-test HTML [--theme light/dark] [--width N] [--height N] [--actions JSON]` | Check [HTML in isolation](widget-test.md). Both commands return JSON with a base64 PNG in `screenshot`. |
| `delete PATH` | Trash a file through Obsidian. |
| `move SOURCE DESTINATION [--dry-run]` | Move a file using Obsidian's link update settings. Use `--dry-run` to check the source and destination without moving. |

## Search within a directory

```bash
obsidian-knowledge search "orchid greenhouse" --path "wiki/Field notes/" --top-k 5
```

`--path` limits keyword and semantic candidates to one vault-relative directory
and its subdirectories before ranking. The trailing slash is optional. Names
are literal and case-sensitive: `wiki/Field notes` excludes `wiki/Field notes-old`.
Absolute paths and `..` components are rejected. A directory with no indexed
notes returns no hits. `--all` bypasses the digest filter only within that directory.

## Choose and explain a search

```bash
obsidian-knowledge search "orchid greenhouse" --explain
obsidian-knowledge search "orchid greenhouse" --mode keyword
obsidian-knowledge search TASK-123 --mode identifier
obsidian-knowledge search "plants that need warmth" --mode vector --explain --json
obsidian-knowledge search --similar wiki/orchid.md --explain
```

| Mode | When to use it |
| --- | --- |
| `auto` (default) | Try hybrid retrieval. If semantic search is unavailable, return keyword results with the fallback reason. |
| `keyword` | Use SQLite full-text search without contacting the embedding service. |
| `vector` | Find related concepts without keyword ranking. Requires query embeddings and a ready vector index. |
| `hybrid` | Require both retrieval methods instead of accepting a keyword fallback. A hit can match just one method. |
| `identifier` | Find one literal key in indexed text without embeddings. A miss returns no hits. |

In `auto` and `hybrid`, a query with one ticket like `TASK-123` (2–10 letters,
2–7 digits) or a name like `get_user_name` (at least three underscore-separated
parts) puts exact matches first. Other results remain available. Use
`--mode identifier` to exclude related results or look up a short code like
`IP`. Supply one alphanumeric key, optionally joined with dots, hyphens or
underscores. Matches ignore case but preserve punctuation and require word
boundaries: `report-TASK-123.md` matches, `TASK 123` and `TASK-1234` do not.
Exact hits have `identifier_match: true` in JSON and a base score of 100
before path weights. Normal path, digest and minimum score filters apply.

Use `--similar` **instead of** `--mode` for an indexed seed note. Explicit
modes report errors when unavailable. An [approximate vector index](ANN.md)
can fall back to exact vector search without changing the requested mode.

`--explain` shows the retrieval method, candidate counts, timings and each
hit's ranking signals, weights and [matching passages](Excerpts.md). A full
candidate pool means more matches may exist outside the shortlist. Try
`--path` to focus retrieval before increasing the result count. The timings
measure work on the search host, not network round trips.

## JSON search output

See also [backfilling creation dates](#backfill-missing-creation-dates) for a
source-checkout script that plans repairs without inferring timestamps.

Use `--json` for scripts and agents:

```bash
obsidian-knowledge search "orchid greenhouse" --json --top-k 5
```

Successful searches write one JSON object to stdout:

```json
{
  "mode": "keyword",
  "degraded_reason": "query embedding unavailable",
  "hits": [
    {
      "path": "wiki/orchid.md",
      "score": 42.1,
      "weight_applied": 1.5,
      "snippet": "Purple orchids grow in the greenhouse."
    }
  ],
  "outside_digest_matches": 0,
  "warnings": []
}
```

`mode` reports the actual method (`keyword`, `identifier`, `vector`, `hybrid` or `similar`).
`degraded_reason` is null unless automatic search fell back to keywords.
Branch on the mode, not the reason's wording. With `--explain --json`,
`diagnostics` includes `timings_ms`, `candidates`, `pool_size`, `pool_saturated`
and `accelerator`. Missing timing stages did not run or were not measured.

Hits use the same filters, weights, snippets, and ordering as text output.
When present, `excerpts` contains up to five matching passages per note with
line ranges. `snippet` is the compact preview. `heading_boost` defaults to 1
when omitted.
Hybrid hits include `vector_score` (cosine similarity) and `text_score`
(normalized BM25) when each signal contributed a candidate. The two best
chunks can be in different sections of the same note. Missing signals count
as zero. The hybrid report's `fusion` field identifies the [ranking
method](configuration.md#hybrid-ranking). With `rrf`, hits also include
one-based `vector_rank`, `text_rank` and `name_rank` for the signals present.
A filename or alias match alone can return a note without a matching body passage.

`score` is a ranking value, not a confidence percentage; scores from different
retrieval modes are not directly comparable. A successful search with no matches
returns `"hits": []` and still includes the retrieval mode and reason.
When keyword retrieval finds no notes in the default digest but other indexed
notes match, `outside_digest_matches` counts them (up to 50) and stderr suggests
rerunning with `--all`. This happens, for example, while a first build or
rebuild has not yet reached digest notes. It is `0` otherwise, including for
hybrid retrieval and `--all` searches.

Search warnings go to stderr. Failed searches exit nonzero and
do not emit a success object. Timeout and busy exit codes are described below.

## Index freshness

`search-status` and `vault_search_status` include a `freshness` object independent
of vector readiness. `worker_running` checks the live watcher lock, not a PID or
a foreground sync. `pending_paths` counts distinct unfinished paths (including
deletions, excluding control requests). `oldest_pending_seconds` measures time
since the oldest outstanding edit was first observed, not time since the last
retry. It is null with no backlog. `last_scan_age_seconds` measures time since
the last complete, readable discovery pass. Unknown measurements are null.

`warnings` reports missing workers, pending paths, unavailable observations or a
scan more than two worker intervals old. Search and remember print warnings to
stderr; JSON searches include them in `warnings`. Doctor includes warnings without
changing its hit-based verdict. A drained queue doesn't prove there were no
missed filesystem events; check scan age and a known hit. Setup runs once and
does not install a [persistent worker](#settled-file-indexing-worker).

## Search health and network access

The default embedding service is Ollama at `http://127.0.0.1:11434`, using
`bge-m3`. If it is unavailable or the model is absent, indexing and search fall
back to keyword retrieval. Install the model with `ollama pull bge-m3`, then
reindex to add embeddings to keyword-indexed files.

Models with the `ollama/` prefix use Ollama’s batch `/api/embed` endpoint directly,
without importing LiteLLM. Other model identifiers retain memweave’s LiteLLM
provider. LiteLLM remains installed because memweave requires it.

`doctor` passes when the index is nonempty and each query returns a result.
`PASS` alone does not confirm semantic ranking or that the intended note ranked
first. Check `vector: enabled` and the printed top paths. The default sample
queries target this project's vault; use `--query` for your own notes. An empty
vault correctly fails this check.

Semantic search needs network access to the embedding endpoint, including
localhost. `EPERM` or `EACCES` indicates blocked access; check permissions before
restarting Ollama. Test the service from a terminal with network access:

```bash
curl --fail http://127.0.0.1:11434/api/tags
```

On Linux, inspect a user service with `systemctl --user status ollama` and
`journalctl --user -u ollama`; omit `--user` for a system service. A user service
normally starts at login. For startup at boot, enable lingering with
`sudo loginctl enable-linger "$USER"`. Running `ollama serve` alone does not
install or enable a service.

Give the Ollama service a stable working directory. A deleted or detached
working directory can make its model runner abort with
`cannot get current path: No such file or directory`, while the HTTP server
stays alive and returns HTTP 500 from `/api/embed`. Restarting recovers the
process but does not prevent recurrence.

For a Linux user service, run `systemctl --user edit ollama` and add:

```ini
[Service]
WorkingDirectory=/
```

Then apply the override:

```bash
systemctl --user daemon-reload
systemctl --user restart ollama
systemctl --user show ollama -p WorkingDirectory
```

The last command should report `WorkingDirectory=/`. For a system service,
use `sudo systemctl` in place of `systemctl --user`. This setting requires no
username or installation path. Other process managers and manual launchers
should likewise start Ollama from a directory that remains mounted and exists
for the process lifetime; on Unix, `(cd / && exec ollama serve)` does this.
[systemd's execution documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#WorkingDirectory=)
describes working-directory defaults and overrides.

Verify model execution, rather than only HTTP availability or model listing:

```bash
curl --fail-with-body http://127.0.0.1:11434/api/embed \
  -H 'Content-Type: application/json' \
  -d '{"model":"bge-m3","input":["embedding health check"]}'
```

Use your configured endpoint and model if they differ. A healthy response
contains a nonempty `embeddings` array. Inspect the response body and service
logs for other failures; a stable working directory does not fix every HTTP 500.

If an encrypted home directory holds the service unit or its required executable,
model, or credentials, don't enable lingering. The user manager can start before
Pluggable Authentication Modules mount the home directory and omit the
unavailable unit. Instead, configure the login session to start the service after
the authentication modules unlock the home directory, or
move the unit and all required runtime data outside the encrypted home directory.

For example, on a desktop that supports autostart files, create
`~/.config/autostart/ollama-after-home-unlock.desktop` with this content:

```ini
[Desktop Entry]
Type=Application
Name=Start Ollama after home unlock
Exec=/bin/sh -c "systemctl --user daemon-reload && systemctl --user start ollama.service"
NoDisplay=true
```

This entry reloads user units after login and starts only `ollama.service`.

If note reads fail with `Operation not permitted` on macOS, grant the parent
process Documents or Full Disk Access, restart it, and retry.

`search`, `remember`, and `doctor` retain a 30-second whole-command deadline,
configurable with `OBSIDIAN_KNOWLEDGE_SEARCH_TTL_SECONDS`. `search --similar`
uses that whole deadline because it has no keyword fallback. For text queries, semantic retrieval
gets `5 + 0.1 × top_k` seconds, using the requested result count before candidate
expansion. This linear allowance starts at semantic retrieval and shares one
absolute deadline across embedding and SQL. It is capped by remaining command
time, reserving two seconds for fallback/response (half the remaining time when
less than four seconds remain). Initialization time therefore reduces available
query time. In automatic mode, slow retrieval falls back to committed keyword results.
The coefficients round up observed cold-query overhead (4.7 seconds) and the
observed 10-to-50-result increase (about 0.1 seconds/result); they are
conservative allowances, not a claim that runtime scales exactly linearly. Search opens an existing database read-only and
never runs migrations, scans the vault, or launches repair work. Candidate pools
expand within sqlite-vec's 4096-chunk ceiling rather than reverting to exhaustive
JSON-vector retrieval. Digest eligibility and per-note deduplication precede
candidate truncation. If excluded or repeated chunks exhaust that ceiling before
establishing the document pool, retrieval reports keyword mode with a candidate-budget
reason instead of silently returning starved hybrid results. Results may contain
fewer than the requested number of hits.

Hybrid searches read the last committed SQLite snapshot while indexing proceeds;
they do not acquire the application writer lock. Keyword and vector retrieval
share one read transaction. Missing/stale vectors report `vector index requires reindex`.
Searches never rebuild indexes or wait for application writers. The obsolete
`--no-rebuild` and `--no-wait` flags are rejected. Real SQLite failures still
surface as errors.

### Settled-file indexing worker

Run one supervised worker per vault/cache, alongside the MCP query service:

```bash
obsidian-knowledge index-worker --vault /absolute/path/to/vault --quiet-seconds 30 --scan-seconds 3600
```

Replace the old hourly reindex shell loop with this command. The worker uses the
already-installed `watchfiles` package and reconciles at startup and every hour.
All instances must use the same vault mount path and cache root: cache identity
includes the absolute vault path. A lifetime lock excludes a second worker.

File events and tool writes feed a durable set of dirty paths. Repeated edits
reset a per-file quiet period; unchanged scans do not. Oldest eligible files run
first. An edit during indexing cancels obsolete work and restarts that file's
cooldown while quiet files proceed. Content is checked before commit. Cancelling
HTTP cannot guarantee Ollama stops computation already in flight; completed
embedding batches remain reusable. Failed files remain pending with a 60-second
retry delay. Unreadable notes remain durable pending work, and directory enumeration
failures retain a reconciliation request; neither permits publication of an
incomplete replacement. Offline embeddings do not mark work complete. Discovery excludes
hidden directories, `_sources`, dependency directories (`node_modules`, `venv`, and `__pycache__`), sync conflicts, and symlinks. Full, targeted, and worker indexing share these admission rules. The worker
reloads validated preferences on each reconciliation and before selecting work;
admission changes trigger a full reconciliation without requiring restart.
Notifications identify changed content but do not independently decide admission.
Policy changes converge through indexing; they are not an immediate search
authorization boundary.

`reindex` requests received while the worker runs coalesce into pending work;
`--force` requests an unpublished replacement generation. Without a worker,
`reindex` drains the same durable queue and generation lifecycle synchronously.
Backend failures surface immediately and leave work pending; foreground commands
do not retry indefinitely. If embeddings are unavailable, keyword-only recovery
uses the existing full-sync path under the same worker ownership lock.
`--force` publishes a keyword-only replacement generation even offline; existing
readers retain their previous generation. A first-time or forced offline build
uses separate staging, so it never consumes an interrupted vector rebuild.
Non-forced offline recovery updates the current keyword index in place.
MCP refresh always queues reconciliation and requires a worker or foreground
`reindex` to make progress.

First builds and embedding-setting changes use a separate generation. Readers
continue using the old generation until pending work completes, then publication
atomically switches `current-generation`. Interrupted builds resume using
`building-generation.json`. Actively edited or failing files can delay this
switch; the previous index remains available. Normal file updates use short
SQLite WAL transactions. Previous generations are retained for rollback and
existing readers; remove obsolete generations only during stopped-service
maintenance. The queue and generations live outside the vault. Restart reconciliation includes
published paths, staged paths, and current files, so notes deleted during downtime
cannot survive only in a resumed generation. Empty vaults publish an initialized,
ready empty database rather than repeatedly rebuilding an absent index.

Embedding identity includes provider, model, endpoint, and chunking settings;
credentials are not part of identity. Only published generation caches are read;
databases at a cache root are ignored. Run `reindex` to build a current generation.
Fingerprint mismatches require a rebuild. Worker, query fallback, and MCP readiness
use the same persisted-readiness contract.

Foreground online indexing deliberately uses the same per-file worker pipeline,
not cross-file embedding batches. This trades batching throughput for one recovery
and publication contract; offline keyword recovery uses the full-sync pipeline.

The worker warms Ollama with an empty `/api/embed` request at startup and every
five minutes, with a separate 120-second timeout and a 60-second retry on HTTP
failure. Embedding requests retain the model for one hour. This keeps model
loading independent of short query deadlines; no note text is embedded by the
warmup request. Other embedding providers do not receive Ollama warmups.

### Indexing progress

Within each note, embedding batches target about five seconds of work, starting
with four chunks and growing to at most 64. Completed batches are cached before
file publication, so interrupted notes can reuse completed work when retried in
the same generation. File text, vectors, and recorded revision publish together.
Interactive foreground reindex announces discovery before showing completed
operations. That counter includes reconciliation and removals, so it does not
measure embedding throughput. While processing a note, the terminal instead
shows how many chunks have embeddings ready, including cache hits. It updates
after completed batch checkpoints, not while waiting for a batch. These counts
do not include note names or text and appear only on interactive stderr.
Ready chunks do not mean the note has been published; a replacement generation
is visible only after every pending file settles.

An offline foreground sync indexes changed files for keyword search. Once the
embedder returns, a replacement generation restores vector coverage. Provider,
model, endpoint, or chunking changes also require a replacement generation.
Normal edits reuse chunk embeddings within the active generation; replacement
generations start with their own embedding cache.

### Index on write

After `write` verifies new bytes, it queues the path without embedding anything.
Repeated saves coalesce. If notification fails, the write remains successful and
stderr reports the failure; periodic reconciliation discovers the content.
Search results retain the previous version until indexing succeeds. The worker
must be running for notifications to make progress.

### Reindex deadlines

`reindex` has no deadline unless you pass `--timeout-seconds`. Always pass it
for scheduled jobs. Zero or negative deadline values disable the deadline.
A hard watchdog allows five extra seconds to terminate stuck native calls and
exits with code 124. If native code blocks while holding Python's interpreter
lock, a separate helper process kills the command with SIGKILL five seconds
after that, so a stuck `reindex` cannot keep the index lock. These deadlines
cover `search`, `remember`, `doctor`, `setup`, and `reindex --timeout-seconds`.

For model, cache, and sandbox settings, see [configuration](configuration.md).
Use `OBSIDIAN_KNOWLEDGE_VAULTS_CONFIG` to select an alternate registry YAML file.

Exit codes are 0 for success (including no search results or reindex skipped
because another process holds the lock), 2 for usage or configuration errors or a
failed `doctor` check, 3 for a deferred `reindex --path`, and 124 for a deadline. Some file or configuration write failures
return 1. Error messages identify the failing path or operation.

## Papercut logs

Record friction that a future agent can avoid with a known workaround, or
that you can fix in your tools, hooks, repositories, configuration, or machine:

```bash
obsidian-knowledge papercut "obsidian-knowledge search stopped producing output after an automatic index rebuild; interrupted after 2 minutes"
```

Keep entries brief and self-contained: name the tool or operation, concrete
symptom or exact error, and relevant trigger. Explain task names or local labels
only if needed to understand or reproduce the problem; otherwise omit them.
Skip one-off transient failures, upstream bugs with no workaround, and limits
outside your control unless they recur or the workaround is non-obvious.

With an identifiable Git `origin`, the command appends to
`wiki/repos/<owner>/<repo>/PAPERCUTS.md`. Otherwise it uses
`wiki/systems/knowledge-base/PAPERCUTS.md`. It records the working directory
and locks the log during writes.

The log directory and lock file must be writable. If access is blocked, use
the host's approved permission mechanism. If access remains unavailable, report
the failure once and continue; do not log a failed papercut with another papercut.

## Vault maintenance

Gardener commands ship with the installed CLI. They do not require executable
scripts from a plugin cache. Use `obsidian-knowledge garden --help` to list
operations, or `obsidian-knowledge garden OPERATION --help` for their arguments.

| Operation | Behavior |
| --- | --- |
| `audit [--index-coverage]` | Report structure, filename, stacked-frontmatter, and convention findings. Structural checks use configured managed zones; filename checks cover visible vault files and folders; content checks cover visible vault Markdown. Findings do not change files or cause a nonzero exit. |
| `unresolved [--offset N --snapshot ID] [--limit N] [--link-contains TEXT]` | Fetch a page of unresolved targets from Obsidian. Pass the returned snapshot with the next offset; restart on change. |
| `orphans` | Get native orphan evidence from Obsidian. |
| `backlinks PATH` | Get backlinks to one unprotected file from Obsidian. |
| `links [--format tsv\|json] [--include-stubs] [--apply]` | Read unresolved-link JSON from stdin. Filter intentional stubs and unmanaged sources; classify recoveries. Apply only unique recoveries; report ambiguous and fuzzy candidates for review. |
| `index PATH [--apply]` | Read reviewed JSON entries from stdin and render an index section. Preserve unrelated sections and prose; require a vault-relative `index.md` path. |
| `questions [--report] [--timestamp ISO_TIME] [--apply]` | Scan managed Markdown for question callouts. Default output is TSV; `--report` previews the standard Markdown report. `--apply` writes `Utility/obsidian-knowledge/reports/open-questions.md`. |
| `frontmatter PATH... [--apply]` | Report possible stacked frontmatter and return nonzero for manual review. Never deletes ambiguous markers, even with `--apply`; they may be valid thematic breaks. Paths must be vault-relative Markdown files. |

Filename checks reuse `illegal_filename_chars` from shared preferences, also
used by the write-time guard. `ILLEGAL_FILENAME` findings include the
vault-relative path and offending characters. They cover attachments and folder
names as well as notes, and are disabled when the character list is absent or
empty. They retain the maintenance exclusions below. The audit never renames
paths; use Obsidian's rename/move commands to preserve internal links.

`EMPTY_FOLDER` means no visible file anywhere under the folder other than
stub `index.md` files. Metadata, blank lines, HTML comments and ATX headings
alone don't count as a body. Even a short redirect counts. This checks
presence, not quality. Compare findings with reviewed exceptions in
`Utility/obsidian-knowledge/needs-attention.md`; leave matching, unchanged
exceptions alone and check new, changed or uncertain cases. The audit keeps
reporting all findings and never removes folders.

Folder maps are optional. Only request `--index-coverage` (MCP
`vault_garden_audit(index_coverage=true)`) for exhaustive navigation checks.
This adds advisory `MISSING_INDEX` and `NOT_INDEXED` findings outside memory
folders. The paged audit uses structural defaults. Index coverage checks recognize existing vault-root targets first, then paths
relative to the source folder and its ancestors, nearest first. A nearer
existing target prevents credit for a different child. This handles common
shortened folder paths without guessing from arbitrary suffixes or aliases.
Heading and block suffixes start at `#`; a literal caret in a filename is not
treated as a block separator. This filesystem check does not certify every
Obsidian link-resolution or filename rule.

Repairs default to previews. Use `--apply` for deterministic repairs; preview
when review would help. Ambiguous link targets and possible stacked frontmatter
require judgment. Link repairs skip HTML comments and fenced, inline, and indented code examples; ambiguous deep list
indentation is conservatively left unchanged.
Maintenance excludes hidden files, dependency directories, protected sources,
Syncthing conflicts, and symlinks. Writes require a managed path, respect
configured read-only paths, reject changed baselines, and use the verified
atomic writer. The standard question report is an allowed derivative state path.
Repairs refuse existing published notes (`dg-publish: true`); use the manual
edit and consent workflow described in [vault protection](hooks.md#vault-protection).
Malformed frontmatter also requires manual repair before applying changes.

```bash
obsidian-knowledge garden audit
obsidian-knowledge garden frontmatter wiki/example.md
obsidian-knowledge garden questions --report
```

## Backfill missing creation dates

From the source checkout, `scripts/backfill_created.py` produces a reviewed JSON
plan before any note changes. It does not infer dates from filesystem creation
or modification times, filenames, or Git commits. Identify metadata properties
that actually recorded creation, or supply independently verified evidence:

```bash
uv run python scripts/backfill_created.py plan \
  --vault /absolute/path/to/vault \
  --plan /tmp/created-review.json \
  --source-field created_at
```

Omit `--source-field` when no trustworthy alias exists. `--source-field` is
repeatable; conflicting values are unresolved. Use `--path` to narrow the scan
to a vault-relative file or folder. With no trusted evidence, a missing date is
reported as unresolved and left alone. Existing `created` properties, including
explicit nulls and empty values, are preserved.

Pass `--syncthing-history /absolute/path/to/.stversions` to discover explicit
`created` properties in archived notes. The script maps Syncthing version
filenames back to their original relative paths; it never uses the archive
filename's timestamp as a creation date. Conflicting historical values remain
unresolved. If the archived and current bodies differ, the proposal has
`requires_review: true` and application skips it. Matching bodies ignore
frontmatter and leading blank lines only. External vetted evidence for the
same date can confirm a historical proposal.

For dates recovered from verified backups or other records, pass `--evidence`
with a JSON file in this format:

```json
{
  "records": [
    {
      "path": "wiki/example.md",
      "created": "2024-06-01T10:30:00-07:00",
      "source": "Verified original creation metadata from backup manifest"
    }
  ]
}
```

The evidence file is an explicitly trusted input; the script validates its
dates, not the truth of its source descriptions. Modification or event dates
are not creation evidence. Future or invalid dates are rejected. Preserve the
original precision and timezone: a known calendar date can be `2024-06-01`,
without inventing a time or offset.

Evidence records may include `requires_review: true` to retain an unconfirmed
lead without applying it. Optional `note_sha256` binds evidence to the current
note bytes; a mismatch is unresolved. Successful create-only tool records can
establish a creation day; an edit, backup observation, or research event alone
cannot. Historical path reuse and renamed notes require particular care.

The plan records each proposal's path, date, source, and original SHA-256, plus
unresolved paths and reasons. Store it outside the vault; it is created with
mode `0600` and an existing plan is never overwritten. Planning is the default
action and does not change notes. Review the plan before running:

```bash
uv run python scripts/backfill_created.py apply \
  --vault /absolute/path/to/vault \
  --plan /tmp/created-review.json
```

Both actions respect configured managed/assisted zones, read-only paths,
creation-template exclusions, protected sources, hidden paths, sync conflicts,
symlinks, and existing published notes. Application rechecks the current policy
and all reviewed baselines before starting. It adds only missing `created`
properties, preserving existing YAML comments, body bytes, line endings, BOM,
permissions, and `updated`/`modified` metadata. File modification time naturally
changes when the file is written.

Each write is atomic and checks the original bytes again immediately before
replacement. The batch is not a filesystem transaction: a concurrent edit can
stop it partway. Rerunning the plan preserves notes that already have `created`.
Retain the plan as the provenance record for the repair.
The application result lists skipped `pending_review` paths separately.

### Accept filename dates and infer additional dates

When approximate dates are acceptable, the separate inference command produces
evidence from a previous plan without changing notes:

```bash
uv run python -m scripts.infer_created \
  --input-plan /tmp/created-review.json \
  --output-evidence /tmp/created-inferred-evidence.json \
  --filename-dates \
  --history /absolute/path/to/vault/.stversions \
  --mtime

uv run python scripts/backfill_created.py plan \
  --vault /absolute/path/to/vault \
  --evidence /tmp/created-inferred-evidence.json \
  --plan /tmp/created-inferred-review.json
```

`--filename-dates` explicitly accepts a valid, nonfuture leading `YYYY-MM-DD`
as authoritative for missing creation dates, ahead of other evidence. This is
opt-in because filenames can otherwise describe a document or event date.
Existing `created` values remain unchanged. Neither command guesses incomplete
dates such as `2024-06`.

For undated filenames, existing verified proposals remain intact. Historical
proposals that previously required review become estimates. Other missing
dates prefer archived `created` metadata; conflicting historical dates use the
earliest value and identify the conflict in the source. Repeat `--dated-path`
for scopes where filename or opening dates describe note-writing and should
be used as estimates. Unlike `--filename-dates`, those dates must not postdate
an available observation.

`--mtime` enables an upper-bound fallback: the earliest valid current/archived
file modification time or `updated`/`modified` property. Optional
`--observations` accepts JSON `records` containing `path`, `observed` (an ISO
date or timestamp), and `source`, for example a backup's first observation or
preserved modification date. These are estimates, not proof of creation.
Filesystem ctime and the timestamps in Syncthing version filenames are never
used. Inferred dates use calendar-day precision in the executing host's local
timezone for filesystem timestamps.

The resulting records and review plan mark approximations with `estimated:
true` and retain their basis in `source`. Accepted filename dates have
`estimated: false`. Evidence binds to each note's SHA-256, and output files are
private, outside the vault, and never overwritten. Applying the reviewed plan
also applies its estimates; review their sources before application. Only the
`created` property is added, so retain the plan to distinguish estimates later.

Link recovery still needs the Obsidian CLI to supply unresolved links:

```bash
obsidian vault="My Vault" unresolved verbose format=json | obsidian-knowledge garden links
```

Use Obsidian's move and rename commands for structural changes so it updates
internal links. The vault-organizer skill describes triage and index review.

## Verification

Run `python scripts/cli_smoke_test.py` from the checkout to exercise every
subcommand and the host-neutral hook interface against a temporary vault. It uses the
installed CLI and configured embedding service; it does not alter your vault or
install Claude plugins. Run `obsidian-knowledge doctor` separately for your real
vault. CI also runs the full smoke test against a freshly installed wheel with
Ollama unavailable to verify keyword-only search on the first run.
