# Architecture

The CLI, Streamable HTTP MCP server, and Claude Code and Codex hooks share vault retrieval and protection
components.

## Codemap

The following directories contain the shared components and host adapters:

| Location | Responsibility |
| --- | --- |
| `lib/vault_index/` | Retrieval, configuration, verified file I/O, papercut logs, and CLI orchestration. |
| `hooks/` | Lifecycle hooks, provider-owned i-insist checkers and rule template, and the dependency-light vault registry. |
| `hooks/hookslib/` | Shared protection, capture, transcript, memory-routing, session primer, and reflection logic. |
| `gardener/` | Installed vault maintenance commands, shared traversal and policy, and reviewed repairs. |
| `scripts/` | Packaging, release, and quality tools. |
| `plugins/obsidian-knowledge/` | Generated Codex distribution; edit root sources and run `scripts/sync_codex_plugin.py`. |

In the retrieval core, `config.py` defines Pydantic configuration models,
`models.py` holds shared result types, `filters.py` handles path filtering and
weights, and `indexer.py` wraps memweave's keyword and dense retrieval.
`embeddings.py` supplies memweave providers: direct Ollama HTTP embeddings for
`ollama/` models, an offline provider for keyword-only indexing, and the default
LiteLLM provider for other model identifiers. Ollama and keyword-only paths never
import LiteLLM.
`vault_files.py` handles confined, verified writes and text patches.
`note_creation.py` reads the opt-in declarative creation defaults from a configured template
and adds missing creation metadata before a new note's atomic write, without
running Templater or changing existing notes.
`templates.py` handles explicit template discovery and creation. It sends
JSON to an isolated `template_worker.py` subprocess. The worker runs the
offline Templater subset in `template_worker.js`; the parent validates the
result and owns the sole create-only write. See [note templates](configuration.md#note-templates).
`vault_listing.py` provides visible traversal and bounded directory discovery.
`vault_rg.py` scans live files using Pydantic Core's Rust regex engine.
`vault_inspect.py` handles bounded text windows and metadata. The
`mcp_inspect.py` adapter exposes those read-only filesystem operations. `mcp_index.py` supplies
persisted index status and write notifications to both adapters. `freshness.py`
reads the watcher lock, successful scan timestamp and queue without triggering
maintenance. `mcp_client.py` maps parsed CLI arguments to named tools on one
configured service; the server's own CLI subprocesses bypass client mode.
`cli_vault.py` and `mcp_server.py` expose these operations. MCP runs search and
live diagnostics through bounded CLI subprocesses. The [warm search
option](MCP.md#keep-search-warm) reuses a serial child over anonymous pipes.
`vector_mirror.py` copies sqlite-vec 0.1 storage blocks rather than decoding
virtual rows individually. After a commit it compares compact block slot maps
in one read snapshot and patches changed float ranges in RAM. It preserves
physical block IDs and slot order, including gaps left by deleted blocks.
This relies on the indexer's delete-plus-insert contract: even same-ID replacements
get new vec0 row IDs. Do not mix in-place vector UPDATEs with slot changes;
they leave no slot evidence. A commit with no slot changes, a schema or model
change, or a generation swap requires a fresh copy. It checks inode and SQLite data version on the
same monitor connection before retrieval and again after pinning the query
snapshot. Only the query's temporary vector view changes; the real generation
still supplies text, ANN signatures, paths and keyword matches. `mcp_garden.py` runs fixed
gardener commands with the server's vault, without accepting arbitrary argv or
using host writer delegation. `native_vault.py` implements app-backed
operations for both adapters, and `obsidian_cli.py` runs the official CLI with
fixed vault selection and filesystem identity checks. Both native and gardener
subprocesses use bounded output and deadlines. `mcp_preview.py` returns bounded image content. `preview.py` and `preview.js`
inspect a server-approved native tab; `widget_test.py` instead sends HTML to a
separate, networkless worker running `widget_worker.cjs`. Never run the worker
in the vault process or use native preview as its fallback.
Obsidian owns app operations and
link rewriting; these tools require a live app. Importing `lib` enables beartype runtime checks.

`vector_search.py` registers a memweave hybrid strategy using sqlite-vec's native
nearest-neighbor query. The worker maintains an optional [ANN shortlist](ANN.md);
the final vector ranking uses the original vectors. Memweave normalizes embeddings, so L2 candidate ordering
matches cosine ordering; the strategy derives cosine scores from L2 distance
without fetching vectors a second time. Each signal contributes its best
eligible chunk per note to [hybrid ranking](configuration.md#hybrid-ranking).
This keeps matches in different sections from competing against each other
without counting overlapping chunks as additional evidence.
Model and source filters apply before candidate selection. The first scan
requests at least 200 chunks so multi-chunk notes need fewer
repeated nearest-neighbor scans. Pools are capped at sqlite-vec's 4096-candidate ceiling; large requests never switch
back to exhaustive JSON-vector retrieval. The strategy owns bounded expansion,
filters digest eligibility, and deduplicates documents before returning candidates.
In automatic mode, budget exhaustion degrades explicitly to keyword retrieval.
Exact directory-scoped queries use the existing chunk path index to restrict nearest
neighbors to a literal directory prefix and apply the same prefix before the
FTS candidate limit. Unscoped vector queries retain the covering index below.
Schema initialization adds a covering `(model, source, id)` chunk index to both
new and existing caches. This keeps candidate eligibility off the large chunk
text/JSON-embedding table without changing ranking, filters, or embedding policy;
no re-embedding is required.
`search_budget.py` carries the command deadline and computes a result-scaled
semantic deadline shared by embedding waits and SQLite progress interruption.
`index_lock.py` coordinates writers and maintenance. Read-only queries bypass
this application lock and use one SQLite WAL snapshot for keyword and vector
retrieval, including during index updates. Rebuild generations are published
separately; query connections never create schema or run maintenance.

The wheel installs `hooks/vault_registry.py` as the top-level `vault_registry`
module, `hooks/vault_preferences.py` as `vault_preferences`,
`hooks/note_frontmatter.py` and `hooks/markdown_spans.py` as dependency-light
shared document parsers, and `hooks/hookslib/` as `hookslib`. The registry owns only host-local vault paths;
preferences own portable policy and relative template selection. Hooks, the CLI, and gardener commands
share these canonical module names in source checkouts and installed wheels.

## Invariants

The static import checker is `scripts/prek_hooks/check_architecture.py`.
Preserve these boundaries:

- `lib` imports neither adapters nor shared hooks. Only `cli.py` dispatches
  to `gardener.cli`. Dependency-light top-level registry, preferences, and
  document-parser modules may be shared with `lib`.
- `hooks/hookslib` imports neither `lib`, `vault_index`, nor `gardener`.
  It may import the shared `vault_registry` and `vault_preferences` modules.
- Hook entrypoints import `hookslib` and may import `lib.vault_index` for the doctor.
- Keep `lib` free of import cycles. Put shared result types in `models.py`.

Gardener commands reuse hook convention checks and the confined, verified vault
writer. Their shared policy excludes hidden files, dependency directories,
protected sources, sync conflicts, and symlinks. Scanners retain their documented
scope; repairs require a writable managed path and an unchanged reviewed baseline.
The skill contains guidance, while executable maintenance code ships in the wheel.

Review dynamic imports and generated subprocess code separately; the checker
covers static imports, including local and relative imports.

Runtime requirements:

- i-insist normalizes tool inputs. Vault checks consume neutral file changes and
  shell commands directly; the provider owns no harness or approval adapter.
- Hooks must not crash the host. Broad catches at entrypoint boundaries are
  deliberate and marked `# allow: exception-handling`.
- Launch Claude Code Python hooks with `uv run --script` and declare every
  third-party import, including those reached through `hookslib`, in the
  script's PEP 723 block. The host's `python3` has no project dependencies.
  `tests/test_hook_launcher.py` enforces both.
- Keep the Codex distribution generated. The `codex-plugin-sync` check detects drift.
- Store caches outside the vault, keyed by vault path, to avoid sync conflicts
  and collisions between vaults.

## Worktree isolation

For isolated feature work, use `new-feature create NAME --no-agent`, then
commit in the worktree and integrate with `new-feature merge NAME` and
`new-feature teardown NAME` from the control checkout. Managed worktrees get
their own `.venv` through `uv sync --group dev` and share the uv package cache.

Install Git hooks with `uv run prek install` from the permanent control checkout:
shared worktree hooks must not reference a disposable interpreter. See
[quality checks](QUALITY.md) for gate ownership. Release CI owns version updates.
Generated `coverage.json` is disposable and does not block worktree teardown.

Tests use temporary caches and disable live Ollama probes. For manual indexing
in concurrent worktrees, set `OBSIDIAN_VAULT_ROOT` and
`OBSIDIAN_KNOWLEDGE_CACHE_ROOT` to a throwaway vault and cache. A real vault's
index is shared across worktrees that target it.

## Bundled indexing libraries

[Memweave Core](https://github.com/crypdick/memweave-core) owns provider cache
keys, query parsing, BM25 conversion, rank fusion, vector shortlisting and exact
reranking, similarity centroids and atomic generation pointers. The application
keeps its existing SQLite schema, generation names and embedding fingerprints:
no rebuild is needed. Markdown chunking, heading boosts, path eligibility,
worker scheduling and live excerpts stay in the application. The adapter uses
the low-level core APIs, not its separate record database constructor.

`names.py` maintains a compact `note_names` table per generation. A writer
backfills from opening FTS chunks in one transaction; new names commit with
their chunks, and deleting the opening chunk removes old names. Until that
table exists, read-only RRF searches use just vector and keyword candidates.
The name query scans normalized names, not chunk bodies or the live vault,
and runs once even when KNN expands its pool.

The core ships under `obsidian_knowledge_vendor.memweave_core`. Verify the
pinned `REVISION` against a local checkout with
`python scripts/vendor_core.py /path/to/memweave-core`. For updates, add
`--update <reviewed-commit>`, review the diff and dependency constraints,
and run the normal merge checks. Do not patch the snapshot in place.

Telemetry is off by default. Set `MEMWEAVE_TELEMETRY=1` and
`MEMWEAVE_TELEMETRY_FILE` to an absolute writable file per service for
JSON lines instead of stderr. Only operation, component, status, duration
and count are reported. Search counts cover retrieved candidates before
final application filtering. The worker reports individual file changes
and direct Ollama embedding batches. Configure your own log collector.

The fixed memweave runtime is vendored under `obsidian_knowledge_vendor.memweave`
and included in both wheels and source archives. Its source commit, license, and
update instructions are in `obsidian_knowledge_vendor/memweave/VENDORED.md`.
Application imports use this private namespace; installing the application does
not install or overwrite the separately distributed `memweave` package. Runtime
requirements are declared directly in the application metadata so registry
installations do not need a Git checkout. Upstream code retains its own tests and
style; application quality tools exclude the bundled source.

## Index worker ownership

`index_worker.py` owns watcher events and periodic reconciliation; `dirty_paths.py`
coalesces durable revisions and quiet deadlines. One worker indexes settled files,
cancels superseded work, and retains failures for retry. Queries never schedule
maintenance. `index_generations.py` publishes rebuilds with an atomic pointer;
existing readers retain their chosen generation. See
[CLI operations](CLI.md#settled-file-indexing-worker).

## Cache identity

`cache_paths.py` selects one host-local, vault-keyed cache root for workers,
queries and MCP status without creating state. An inaccessible default base uses
the sandbox base; explicit overrides never silently fall back. Once selected,
concrete generations fail on storage errors rather than relocating away from
their queue and publication pointer.
