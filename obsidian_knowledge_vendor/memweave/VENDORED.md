# Vendored memweave

Source: https://github.com/crypdick/memweave
Commit: 93d729a658b95fc6d78166eb2d007941c9c8e0d3
Upstream: https://github.com/sachinsharma9780/memweave
License: MIT (see LICENSE in this directory).

This is the runtime package from that commit, bundled in Obsidian Knowledge's
wheel and source distribution. It is not a separately installed dependency.
Imports use the private obsidian_knowledge_vendor.memweave namespace so this
copy cannot overwrite another application's memweave installation. The other
local adaptation replaces distribution-metadata version lookup with
its fixed source version, 0.2.1, because no separate memweave distribution exists.

To update, copy the memweave/ runtime directory and LICENSE from a reviewed
commit of the fork, retain this provenance file, relocate internal imports to the private namespace,
and reapply the version
adaptation. Copy no bytecode or caches. Update the recorded commit, synchronize
the runtime requirements in pyproject.toml with the fork's pyproject.toml, and
run the library tests plus the application's full checks and isolated wheel
installation check. Fork changes remain reviewable in the source repository.

Application adaptations also include read-only search connections (no schema
writes or startup scan), WAL writer connections, a semantic SQL progress budget,
and a content-identity check before committing single-file updates. Preserve
these when refreshing the vendored source; worker and search regressions cover
their externally observable behavior. Single-file updates also expose optional
count-only embedding progress after cache lookup and batch checkpoints.

KeywordSearch accepts a literal absolute directory prefix to filter FTS
matches before the hybrid candidate limit.

Search accepts an optional absolute monotonic deadline; the caller shares it across
embedding and SQLite progress interruption. Read-only initialization no longer
starts an independent fixed SQL timer. An optional `timings_ms` mapping records
just the embedding call, excluding SQLite startup, for retrieval diagnostics.

Rebuild checkpoints resume only when their serialized provider fingerprint exactly
matches the current format. Do not restore older-target normalization; mismatches
start a fresh rebuild.

The patched fork now imports RawSearchRow, build_fts_query, bm25_rank_to_score,
sha256_text and make_provider_key from the sibling memweave_core snapshot.
Retain those imports instead of restoring duplicate definitions. See the
bundled indexing libraries section in docs/ARCHITECTURE.md for the update path.

Keep the optional FileIndex writer hook: install only on writable connections
and replace file metadata inside the file transaction, after inserting chunks.
Obsidian Knowledge supplies the filename and alias policy.

The vault adaptation stores signed int8 embeddings in chunks, embedding_cache
and chunks_vec. Preserve the migration, cache codec, cosine search, and
memweave_core vector reader adaptations when refreshing either package.
