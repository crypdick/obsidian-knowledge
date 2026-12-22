# Optional topic overviews

Use an overview to explain ownership, trade-offs, exceptions or reading order.
Link selectively. Don't mirror the folder listing or duplicate MEMORY.md.
Preserve metadata and working routes. Example:

```markdown
# Sync

Sync distributes changes; it does not replace [[backups]].
For conflicts, check [[metadata races]] before changing watcher settings.
```

Use path prefixes to disambiguate links, especially sibling indexes.

## Reviewed index editing

Review child content to choose descriptions. The helper accepts reviewed
entries; it does not infer categories or descriptions:

```json
{
  "section": "Reference",
  "entries": [
    {"target": "wiki/topic/reference/index", "label": "Reference", "description": "protocols and guides"},
    {"target": "wiki/topic/note", "description": "topic overview"}
  ]
}
```

Pass reviewed entries as JSON:

```bash
obsidian-knowledge garden index wiki/topic/index.md --apply < entries.json
```

Omit `--apply` to preview. Supply `"title": "Topic"` instead of `section`
when creating a flat index. For an
existing sectioned index, `section` must identify one leaf heading exactly.
Multiple entry blocks, continuation text, and fenced examples are refused for
manual review.

Only the selected entry block is sorted: subfolder indexes first, then files
alphabetically. Existing matching entries are updated; other prose and sections
are preserved. Targets must exist and be visible. Protected sources, hidden
paths, symlinks, read-only paths, and paths outside managed zones are refused.
Applied writes use `obsidian-knowledge write`.

## Stale path-based wikilinks

Resolve the intended existing file before replacing a stale path. Prefer a
vault-relative target when basenames collide. See `broken-links.md` for safe
prefix recovery and ambiguity rules.

## Move files

Use `obsidian-knowledge move SOURCE DESTINATION` with vault-relative paths
or native Obsidian moves, not filesystem `mv`. Verify destination and affected
links; never simulate a move with overwrite/delete. Native example:

```bash
obsidian move path="old/path.md" to="new/folder/file.md" silent
```

Repair stale links when encountered.
