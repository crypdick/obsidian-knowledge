"""memweave wrapper for vault retrieval.

Hybrid retrieval over a vault: BM25 (FTS5) + dense vectors (Ollama/local
embeddings), fused by note. Vector lane is on by default;
the wrapper probes Ollama at construction and degrades to FTS-only if the
embedding endpoint is unreachable or the chosen model isn't pulled.

memweave API notes (verified against memweave source, 2026-05-09):
- Main class is ``memweave.MemWeave`` (not ``memweave.Store``).
- All public methods are async coroutines — wrapped here with asyncio.run().
- File discovery uses ``workspace_dir/memory/`` + ``extra_paths``. We leave
  ``workspace_dir/memory/`` empty and drive indexing entirely via
  ``extra_paths`` (set to the filtered vault file list on each reindex).
- Stored file paths are absolute. We convert to vault-relative on output.
- ``IndexResult`` fields: ``files_indexed``, ``files_skipped``, ``files_deleted``.
- ``status().files`` gives file count.
- Deletion of stale files is handled by ``store.index()`` comparing
  ``extra_paths`` to the DB's stored paths.
- ``sync.on_search=True`` (memweave default) triggers an auto-reindex on every
  search, which DELETES all stored chunks when extra_paths=[]. We always set
  ``sync=SyncConfig(on_search=False)`` to prevent destructive auto-sync.
- Search ``min_score`` defaults to 0.35 in memweave QueryConfig. We pass 0.0 for hybrid and -1.0 for cosine
  and let ``apply_filters`` handle thresholding.

Embedding defaults (this wrapper):
- Model: ``ollama/bge-m3`` (8192-token context, multilingual, ~2.3GB).
  Picked over mxbai-embed-large because mxbai's 512-token context overran
  on long uninterrupted paragraphs (logged in changelog 2026-05-09).
- API base: ``http://127.0.0.1:11434`` (Ollama default).
- API key: empty placeholder (LiteLLM/Ollama doesn't require one).
- Chunking: tokens=320, overlap=64 — well under bge-m3's 8192 ceiling, and
  also safe if a user swaps in a 512-ctx model later.
- Override any of the above via ``MEMWEAVE_EMBEDDING_MODEL``,
  ``MEMWEAVE_EMBEDDING_API_BASE``, ``MEMWEAVE_EMBEDDING_API_KEY``.

Fail-soft behavior: ``vector_enabled=True`` by default. On construction we do
a quick HTTP probe of the Ollama tags endpoint; if it fails or the chosen
model isn't listed, we silently flip vector off for this process and surface
the reason via ``self.vector_status``. The doctor SessionStart hook reads
the same probe and prints a one-line reminder.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import Any

from lib.vault_index.cache_paths import default_cache_dir as default_cache_dir
from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.embeddings import make_embedding_provider
from lib.vault_index.embeddings import ollama_probe as _ollama_probe
from lib.vault_index.excerpts import Evidence
from lib.vault_index.filters import apply_filters, path_passes
from lib.vault_index.identifiers import promote_identifiers
from lib.vault_index.index_lock import index_lock
from lib.vault_index.index_policy import index_path, indexable
from lib.vault_index.index_state import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_TOKENS,
    FINGERPRINT_FILENAME,
    embedding_fingerprint,
    embedding_settings,
    vector_issue,
)
from lib.vault_index.keyword import sqlite_fts_search
from lib.vault_index.models import Hit, IndexBusyError, Progress, SearchDiagnostics, SearchMode, SearchReport
from lib.vault_index.names import NameIndex
from lib.vault_index.search_budget import measure, semantic_deadline
from lib.vault_index.vector_search import CandidateBudgetError, IndexedHybridSearch
from obsidian_knowledge_vendor import memweave
from obsidian_knowledge_vendor.memweave.embedding.checkpoint import EmbeddingProgress
from obsidian_knowledge_vendor.memweave_core.telemetry import observe

# Local embeddings do not need a public model-pricing download. LiteLLM reads
# this at its first lazy import; preserve an explicit operator override.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")


@dataclass
class SyncStats:
    indexed: int
    skipped: int
    deleted: int


def _rescale(raw: float) -> float:
    """Multiply raw BM25/hybrid score by 100 for readable digest display."""
    return round(raw * 100, 1)


def search_path_prefix(vault: Path, path: str | None) -> str:
    # NOTE: docs/CLI.md: --path is a literal directory, not a filename or glob.
    if path is None:
        return ""
    if not path:
        raise ValueError("search path must not be empty")
    return os.path.join(index_path(vault, path), "")


class Indexer:
    """Vault-aware wrapper around memweave.

    Uses memweave's FTS5 (BM25) backend for keyword retrieval. Index-time
    path filtering is applied by computing the allowed file list before each
    ``index()`` call and passing it as ``extra_paths`` — files excluded by
    config never enter the store.

    All memweave calls are async internally; this class exposes a synchronous
    interface via ``asyncio.run()``.

    ``cache_dir`` names one concrete generation, never a cache root or pointer.

    A single ``MemWeave`` instance is created at construction and reused for
    all operations. ``full_reindex()`` closes and recreates it with updated
    ``extra_paths`` so memweave's deletion detection sees exactly the
    currently-allowed file set.
    """

    def __init__(
        self,
        vault_root: Path,
        cache_dir: Path,
        config: VaultIndexConfig,
        *,
        vector_enabled: bool = True,
        skip_probe: bool = False,
    ):
        self.vault_root = vault_root.resolve()
        self.cache_dir = cache_dir
        self.config = config
        self._vector_enabled = vector_enabled
        self.vector_status = "disabled-by-caller"
        cache_dir.mkdir(parents=True, exist_ok=True)

        if vector_enabled and not skip_probe:
            model, api_base, _ = embedding_settings()
            ok, msg = _ollama_probe(api_base, model)
            self.vector_status = msg
            if not ok:
                self._vector_enabled = False

        # Why persisted vectors cannot serve searches yet, or None when ready.
        # Search never repairs this inline; the independent worker owns updates.
        self.vector_issue = vector_issue(self.cache_dir) if self._vector_enabled else None

        # Start with an empty-extra_paths store for read-only queries.
        # full_reindex() will replace this with the full allowed-paths store.
        self._store = self._make_store(extra_paths=[])

    @property
    def vector_enabled(self) -> bool:
        return self._vector_enabled

    def _make_store(self, extra_paths: list[str]) -> memweave.MemWeave:
        config = self._make_config(extra_paths=extra_paths)
        store = memweave.MemWeave(
            config,
            file_index=NameIndex(),
            embedding_provider=make_embedding_provider(config.embedding, enabled=self._vector_enabled),
        )
        if self._vector_enabled:
            store.register_strategy(
                "hybrid", IndexedHybridSearch(config.query.hybrid, fusion=self.config.fusion)
            )
        return store

    def _fingerprint_path(self) -> Path:
        return self.cache_dir / FINGERPRINT_FILENAME

    def _write_fingerprint(self, *, indexed: int) -> None:
        # An offline sync that indexed files leaves their chunks without
        # vectors; mark it so the next online sync is reported as catching up.
        if self._vector_enabled:
            fingerprint = embedding_fingerprint()
        elif indexed:
            fingerprint = "keyword-only"
        else:
            return
        with contextlib.suppress(OSError):
            self._fingerprint_path().write_text(fingerprint)

    def _make_config(
        self,
        extra_paths: list[str],
    ) -> memweave.MemoryConfig:
        """Build a MemoryConfig for our vault-wrapper use case.

        Key non-defaults:
        - ``progress=False`` — suppress rich/spinner output.
        - ``sync.on_search=False`` — prevent auto-reindex on search.
        - ``vector.enabled`` — driven by the constructor-resolved value
          (probe may have flipped it off).
        - ``chunking`` — 320/64 (vs memweave default 400/80) so even a
          512-token-context model can't overrun.
        - ``embedding`` — defaults to ``ollama/bge-m3`` at
          ``http://127.0.0.1:11434``. Override via ``MEMWEAVE_EMBEDDING_MODEL``,
          ``MEMWEAVE_EMBEDDING_API_BASE``, ``MEMWEAVE_EMBEDDING_API_KEY``.
        """
        model, api_base, api_key = embedding_settings()
        embedding_kwargs: dict[str, Any] = {"model": model, "api_base": api_base}
        if api_key is not None:
            embedding_kwargs["api_key"] = api_key

        return memweave.MemoryConfig(
            workspace_dir=str(self.cache_dir),
            db_path=str(self.cache_dir / "index.sqlite"),
            progress=False,
            extra_paths=extra_paths,
            embedding=memweave.EmbeddingConfig(**embedding_kwargs),
            chunking=memweave.ChunkingConfig(tokens=DEFAULT_CHUNK_TOKENS, overlap=DEFAULT_CHUNK_OVERLAP),
            vector=memweave.VectorConfig(enabled=self._vector_enabled),
            sync=memweave.SyncConfig(on_search=False),
            query=memweave.QueryConfig(hybrid=memweave.HybridConfig(candidate_multiplier=1)),
        )

    def _abs_to_rel(self, abs_path: str) -> str:
        """Convert an absolute path to vault-relative. Passthrough if outside vault."""
        try:
            return str(Path(abs_path).relative_to(self.vault_root))
        except ValueError:
            return abs_path

    def row_count(self) -> int:
        """Number of files currently indexed."""
        status = asyncio.run(self._store.status())
        return status.files

    def indexed_paths(self) -> list[str]:
        """All currently-indexed paths, relative to vault_root."""
        database = self.cache_dir / "index.sqlite"
        if not database.exists():
            return []
        # MemWeave.files() loads and decodes every chunk's JSON embedding to
        # count chunks. Path-only refresh bookkeeping needs only the files table.
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            return [self._abs_to_rel(path) for (path,) in connection.execute("SELECT path FROM files")]

    def _allowed_vault_files(self) -> list[str]:
        """Return absolute paths of all vault .md files passing index filters, digest first."""
        allowed = []
        for abs_path in self.vault_root.rglob("*.md"):
            rel = str(abs_path.relative_to(self.vault_root))
            if indexable(self.vault_root, rel, self.config):
                allowed.append((not path_passes(rel, self.config.digest), rel, str(abs_path)))
        # Index digest notes first so a slow first build or rebuild makes the
        # notes searched by default available earliest.
        return [abs_path for _later, _rel, abs_path in sorted(allowed)]

    def full_reindex(
        self, force: bool = False, *, blocking: bool = False, progress: Progress | None = None
    ) -> SyncStats:
        """Walk vault, index every markdown file matching index filters.

        Closes the current MemWeave instance and creates a new one with
        ``extra_paths`` set to the filtered file list. memweave's ``index()``
        handles hash-skip logic (unchanged files are skipped unless
        ``force=True``) and automatic deletion of stale DB entries (paths
        previously in the DB that are no longer in ``extra_paths``).

        Writes the embedder fingerprint after a successful run so the next
        Indexer init can detect a model change and auto-rebuild.
        """
        with index_lock(self.cache_dir, exclusive=True, blocking=blocking):
            return self._full_reindex_unlocked(force=force, progress=progress)

    def _full_reindex_unlocked(self, force: bool = False, *, progress: Progress | None = None) -> SyncStats:
        """Run memweave index assuming the caller owns the exclusive lock."""
        # Close the current store before opening a new one on the same DB.
        asyncio.run(self._store.close())

        allowed = self._allowed_vault_files()
        self._store = self._make_store(extra_paths=allowed)
        result = asyncio.run(self._store.index(force=force, progress_callback=progress))
        self._write_fingerprint(indexed=result.files_indexed)
        self.vector_issue = vector_issue(self.cache_dir) if self._vector_enabled else None
        return SyncStats(
            indexed=result.files_indexed,
            skipped=result.files_skipped,
            deleted=result.files_deleted,
        )

    def index_paths(self, rel_paths: list[str]) -> SyncStats:
        """Bring specific vault files or folders up to date without walking the vault.

        Existing allowed notes are indexed (hash-skipped, reusing cached chunk
        embeddings, so a moved note embeds nothing new). Index entries at or
        under a path that is now missing or excluded are removed, which keeps
        deletes and moves consistent. Raises ``IndexBusyError`` instead of
        waiting for another index writer.
        """
        if not self._vector_enabled:
            raise IndexBusyError(f"vector embeddings unavailable ({self.vector_status})")
        if self.vector_issue is not None:
            raise IndexBusyError(f"vector index not ready ({self.vector_issue})")
        indexed = skipped = deleted = 0
        with index_lock(self.cache_dir, exclusive=True, blocking=False):
            stored = self.indexed_paths()
            for rel in rel_paths:
                root = index_path(self.vault_root, rel)
                present = sorted(root.rglob("*.md")) if root.is_dir() else [root] if root.is_file() else []
                keep = {str(path.relative_to(self.vault_root)) for path in present}
                keep = {path for path in keep if indexable(self.vault_root, path, self.config)}
                for path in sorted(keep):
                    result = asyncio.run(self._store.add(self.vault_root / path))
                    indexed += result.files_indexed
                    skipped += result.files_skipped
                for path in stored:
                    if (path == rel or path.startswith(f"{rel.rstrip('/')}/")) and path not in keep:
                        deleted += asyncio.run(self._store.remove(self.vault_root / path))
        return SyncStats(indexed=indexed, skipped=skipped, deleted=deleted)

    async def initialize_empty(self) -> None:
        """Initialize readiness only for an empty generation, without embedding files."""
        try:
            with index_lock(self.cache_dir, exclusive=True, blocking=False):
                if self.indexed_paths():
                    return
                await self._store.open()
                self._write_fingerprint(indexed=1)
        finally:
            await self._store.close()

    async def index_settled_path(
        self, relative: str, *, embedding_progress: EmbeddingProgress | None = None
    ) -> SyncStats:
        """Commit one settled file, rolling back interrupted or superseded work."""
        path = index_path(self.vault_root, relative)
        try:
            with index_lock(self.cache_dir, exclusive=True, blocking=False):
                if indexable(self.vault_root, relative, self.config):
                    with observe("upsert", 1):
                        result = await self._store.add(
                            path, force=True, embedding_progress=embedding_progress
                        )
                    stats = SyncStats(result.files_indexed, result.files_skipped, 0)
                else:
                    with observe("delete", 1):
                        stats = SyncStats(0, 0, int(await self._store.remove(path)))
                self._write_fingerprint(indexed=1)
                return stats
        finally:
            await self._store.close()

    def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        min_score: float | None = None,
        override_digest_filter: bool = False,
        path: str | None = None,
        mode: SearchMode = "auto",
    ) -> list[Hit]:
        """Return ranked hits; see search_report for retrieval metadata."""
        return self.search_report(
            query,
            top_k=top_k,
            min_score=min_score,
            override_digest_filter=override_digest_filter,
            path=path,
            mode=mode,
        ).hits

    def _retrieve(
        self, query: str, candidate_count: int, top_k: int, strategy: IndexedHybridSearch
    ) -> list[memweave.SearchResult]:
        try:
            # NOTE: docs/CLI.md "Search health and network access" documents
            # bounded semantic retrieval over committed read-only snapshots.
            deadline = semantic_deadline(top_k)

            async def bounded_search() -> list[memweave.SearchResult]:
                try:
                    await self._store.close()
                    return await asyncio.wait_for(
                        self._store.search(
                            query,
                            max_results=candidate_count,
                            min_score=-1.0 if strategy.vector_only else 0.0,
                            deadline=deadline,
                            timings_ms=strategy.diagnostics.timings_ms,
                        ),
                        timeout=max(0.0, deadline - time.monotonic()),
                    )
                finally:
                    await self._store.close()

            with observe("search") as measurement:
                rows = asyncio.run(bounded_search())
                measurement.count = len(rows)
                return rows
        except (sqlite3.OperationalError, memweave.StorageError) as exc:
            if "database is locked" in str(exc).lower():
                raise IndexBusyError(f"vault index is busy: {exc}") from exc
            raise

    def _semantic_hits(
        self, query: str, limit: int, top_k: int, strategy: IndexedHybridSearch
    ) -> list[Hit] | str:
        """Return semantic results or a known condition eligible for automatic fallback."""
        if not self._vector_enabled:
            return self.vector_status
        if self.vector_issue is not None:
            return "vector index requires reindex"
        self._store.register_strategy("hybrid", strategy)
        try:
            raw = self._retrieve(query, limit, top_k, strategy)
        except IndexBusyError:
            return "index update in progress"
        except TimeoutError as exc:
            if type(exc) is not TimeoutError:
                raise
            return "semantic search exceeded its budget"
        except memweave.SearchError as exc:
            if isinstance(exc.__cause__, CandidateBudgetError):
                return str(exc.__cause__)
            # bge-m3 can return input-specific NaN embeddings on CUDA.
            # https://github.com/ollama/ollama/issues/15582
            # https://github.com/ollama/ollama/issues/16625
            if "query_vec (got None)" in str(exc):
                return "query embedding unavailable"
            if "interrupted" in str(exc):
                return "semantic SQL exceeded its budget"
            if "chunks_vec" in str(exc):
                return "vector index unavailable"
            raise
        return [
            Hit(
                path=self._abs_to_rel(r.path),
                score=_rescale(r.score),
                heading_boost=strategy.boosts.get(r.path, 1.0),
                vector_score=r.vector_score,
                text_score=r.text_score,
                vector_rank=strategy.vector_ranks.get(r.path),
                name_rank=strategy.name_ranks.get(r.path),
                text_rank=strategy.text_ranks.get(r.path),
            )
            for r in raw
        ]

    def search_report(
        self,
        query: str,
        *,
        top_k: int | None = None,
        min_score: float | None = None,
        override_digest_filter: bool = False,
        path: str | None = None,
        mode: SearchMode = "auto",
        explain: bool = False,
    ) -> SearchReport:
        """Use exactly the requested signals; only automatic search degrades to keywords."""
        start = perf_counter()
        prefix = search_path_prefix(self.vault_root, path)
        overrides: dict[str, int | float] = {}
        if top_k is not None:
            overrides["top_k"] = top_k
        if min_score is not None:
            overrides["min_score"] = min_score
        config = VaultIndexConfig.model_validate(self.config.model_dump() | overrides)
        limit = max(50, config.top_k * 5)
        diagnostics = SearchDiagnostics()
        timings = diagnostics.timings_ms
        evidence = Evidence()

        def keep(relative: str) -> bool:
            return override_digest_filter or path_passes(relative, config.digest)

        reason = None
        candidates: list[Hit] = []
        if mode not in ("keyword", "identifier"):
            strategy = IndexedHybridSearch(
                self._store.config.query.hybrid,
                lambda p: keep(self._abs_to_rel(p)),
                path_prefix=prefix,
                fusion=config.fusion,
                heading_boost=config.heading_boost,
                vector_only=mode == "vector",
                diagnostics=diagnostics,
                evidence=evidence,
            )
            result = self._semantic_hits(query, limit, config.top_k, strategy)
            if isinstance(result, str):
                if mode != "auto":
                    raise ValueError(f"{mode} search unavailable: {result}")
                reason = result
            else:
                candidates = result

        keyword = mode == "keyword" or reason is not None
        if keyword:
            # Never reuse excerpts from an aborted vector query.
            evidence = Evidence()
            search = partial(
                sqlite_fts_search,
                self.vault_root,
                self.cache_dir,
                query,
                limit,
                path_prefix=prefix,
                evidence=evidence,
            )
            with measure(timings, "keyword"):
                candidates, full = search(keep)
            diagnostics.accelerator = "fts5"
            diagnostics.pool_size = limit
            diagnostics.pool_saturated |= full
            diagnostics.candidates["keyword"] = len(candidates)
        candidates = promote_identifiers(
            mode,
            query,
            candidates,
            self.vault_root,
            self.cache_dir,
            prefix,
            limit,
            keep,
            evidence,
            diagnostics,
        )
        with measure(timings, "filtering"):
            hits = apply_filters(candidates, config, override_digest_filter=override_digest_filter)
        hidden = 0
        if keyword and not (hits or override_digest_filter):
            with measure(timings, "keyword"):
                hidden = len(search()[0])
        with measure(timings, "excerpts"):
            hits = evidence.attach(self.vault_root, hits, query)
        timings["total"] = (perf_counter() - start) * 1000
        return SearchReport(
            mode="keyword" if keyword else "hybrid" if mode == "auto" else mode,
            fusion=None if keyword or mode in ("vector", "identifier") else config.fusion,
            degraded_reason=reason,
            hits=hits,
            outside_digest_matches=hidden,
            diagnostics=diagnostics if explain else None,
        )
