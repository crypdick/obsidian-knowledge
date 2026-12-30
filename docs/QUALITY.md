# Quality checks

`pyproject.toml`, `prek.toml`, and `scripts/prek_hooks/` own enforced settings.
Use checks appropriate to the change; do not duplicate automated gates with
manual checklists.

## Verification

Use `uv run pytest --no-cov tests/test_relevant_area.py` for targeted tests.
Pytest defaults to short tracebacks so fixture arguments such as inherited
environment dictionaries stay out of routine failure output.
The full gate runs through `new-feature merge` before integration and in CI:

```bash
uv run prek run --all-files --stage manual
```

Commits run file checks. Do not repeat the full gate at commit or after merge.
For coverage alone, use `uv run prek run pytest --stage manual`; missing lines
and branches appear in the terminal and ignored `coverage.json`. Preserve the
100% statement-and-branch floor rather than lowering it to pass.

Tests use temporary caches and a stubbed Ollama probe; they do not validate a
live embedding service. Use `python scripts/cli_smoke_test.py` when live backend
validation is relevant. For manual indexing, isolate the vault and cache as
[described in the architecture](ARCHITECTURE.md#worktree-isolation).

Native-operation tests execute generated JavaScript against an app stub and
require `node` on PATH (provided by the CI runner). They do not replace live
Obsidian validation.

## Comparing hybrid rankings offline

Use a read-only SQLite snapshot of one ready generation. This proxy tests
retrieval of another section in the same note, not relevance to user queries.
Keep all inputs local and report only aggregate metrics.

1. For every path with at least two embedded chunks of the active model, hold
   out the chunk with the lowest ID. Use its cached embedding for vector
   search and its first five matches of `[A-Za-z]{5,}` joined with spaces
   for keyword search. Skip chunks without matches.
2. Request 201 candidates per signal with `IndexedHybridSearch.vector_rows`
   and `KeywordSearch.search`, without path filters. Drop the held-out ID
   and keep the first 200 per signal. Leave the full index intact for BM25.
3. Compare weighted and reciprocal rank fusion via
   `IndexedHybridSearch._fuse_notes` before path weighting. For the historical
   baseline, run memweave's `merge_hybrid_results` then keep the first hit
   per path.
4. Record the rank of the held-out path. Report hits at 1, 5 and 10 plus
   mean reciprocal rank at 10 (average of `1 / rank`, zero for ranks outside
   the first ten). Overlapping chunks can inflate all three methods' scores.

To compare heading boosts, force exact retrieval with
`OBSIDIAN_KNOWLEDGE_ANN=exact` and reuse the same candidate lists for each
multiplier. Pass the query string to `_fuse_notes(vectors, keywords, query)`
with `fusion="rrf"` and `heading_boost` set on `IndexedHybridSearch`. Compare
against `1.0` (no boost) using the same MRR@10 and top-k metrics. Check
top-1 losses independently: a small MRR gain can conceal first-hit regressions.

## Important limits

- Strict mypy checks retain configured exceptions; passing does not mean every
  function is annotated. Beartype does not exhaustively validate containers;
  Pydantic owns model fields.
- Complexity and file-size limits retain existing exemptions. Split cohesive
  behavior when changing oversized modules, not as unrelated cleanup.
- Review broad lint, typing, path, and API changes for adapter compatibility.
  Do not enable every lint rule, formatter preview, or unsafe automatic fixes.
- Dependency release delays are not a safety guarantee. Validate configuration
  with the tool that owns it.

## Documentation and agent guidance

Update affected docs with defaults, paths, commands, or behavior changes. Follow
code's `NOTE:` back-pointers and regenerate the Codex copy after hook or skill
edits. Keep architectural boundaries documented when they change.

The session primer owns runtime vault and memory context. The
[obsidian-knowledge skill](https://github.com/crypdick/obsidian-knowledge/blob/main/skills/obsidian-knowledge/SKILL.md)
owns capture, filing, memory limits, changelogs, and papercuts. The
[vault-organizer skill](https://github.com/crypdick/obsidian-knowledge/blob/main/skills/vault-organizer/SKILL.md)
owns structural maintenance. The knowledge-curator skill owns semantic review.
All three use `skills/obsidian-knowledge/references/organization.md`. Keep reminders focused on routing rather than
repeating those procedures.
