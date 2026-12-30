# Which passage matched?

Use `obsidian-knowledge search "orchid care" --explain` to see the matching
passages in each note. Plain output shows the first preview. [JSON](CLI.md#json-search-output)
and [MCP search](MCP.md#tools) include `excerpts` when available, even without
diagnostics.

Each excerpt gives the indexed chunk's **one-based, inclusive** `start_line`
and `end_line`, a compact `text` preview, and scores for the methods that
returned it. Line ranges may overlap. Scores on excerpts describe chunks,
not the final weighted note. `vector_score` is cosine similarity. `text_score`
is normalized BM25 in hybrid mode or negated SQLite BM25 in keyword mode.

Search considers up to five chunks per note from each candidate list,
best first. It alternates keyword and vector matches, starting with keyword.
A chunk returned by both methods gets both scores. A note shows at most
five distinct previews. A literal match highlights the strongest matching
line; without a literal match, the preview shows the passage, including both
ends if it exceeds 240 characters. Ellipses mark omitted text.

Search checks chunk text and line ranges against the current file before
showing them. If a note changed since indexing, stale passages disappear,
but its path and score may still appear. Unreadable or symlinked notes
return no preview. Check `search-status` for index lag.
