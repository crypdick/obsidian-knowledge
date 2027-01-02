# Approximate nearest-neighbor search

The vault writer converts legacy float vectors and JSON embedding caches to
signed int8 on first writable open, without contacting the embedding service.
Each vector uses its own peak magnitude. Native cosine distance cancels that
scale. Exact search means exhaustive comparison of quantized vectors, not
recovery of the original floats. Rebuild the index before downgrading.

For large indexes, Obsidian Knowledge can compare compact signatures before
reading full vectors. This speeds up vector, hybrid and similar-note searches.
It can miss a neighbor: exact reranking corrects the order and scores of
shortlisted chunks but cannot retrieve a chunk outside the shortlist.

Use [search diagnostics](CLI.md#json-search-output) to see the last vector
scan's `accelerator`: `ann` or `exact`. To compare a local result with exact
search, use the same index and query:

```sh
obsidian-knowledge --local search "orchid care" --mode vector --explain
OBSIDIAN_KNOWLEDGE_ANN=exact obsidian-knowledge --local search "orchid care" --mode vector --explain
```

In client mode, set the override on the search server, not the client. Setting
it on the worker skips signature maintenance without deleting stored data.

## Index lifecycle

The worker or foreground reindex creates signatures automatically once the
generation has at least 4,096 chunks. A normal reconciliation suffices for an
older cache. No new embeddings, network service or separate index files are
needed. Each signature stores one bit per vector component alongside the
chunk ID, path, model and source in the same SQLite generation.

The writer updates those fields and marks new or changed signatures pending
in the same transaction as the chunk changes. Deletes remove signatures.
When indexing settles, the worker fills pending signatures under the generation
writer lock in one transaction. Searches never build or repair the index.
They use exact vectors while signatures are missing or pending, or if the
accelerator fails. The next reconciliation retries maintenance. Binary
quantization needs a vector dimension divisible by eight.

## Candidate selection

1. Filter signatures by model, source and directory. Compare their bits
   with the query signature by Hamming distance (number of differing bits).
   This scans compact signatures, not a graph or a sublinear index.
2. Keep eight times the requested chunk pool, up to 4,096 IDs. Use the exact
   path if fewer IDs qualify or the requested pool already reaches 4,096.
3. Rank those candidates using the original float vectors. Digest filters,
   note deduplication and ranking still apply.

## Check recall and latency

Use a read-only snapshot of a ready index. Take the first 100 chunk IDs in
lexical order for the active model. Use each stored vector as a query for
`IndexedHybridSearch.vector_rows` with a pool of 201, no source or directory
filter, and alternate which accelerator runs first. Confirm the reported
accelerator for each run. Remove the seed ID and compare the first 10, 50
and 200 results to the exact result at each cutoff. Average the fraction of
matching IDs. Time the vector lookup alone, excluding embedding, indexing
and CLI startup. Report aggregate results only. This checks approximation
against exact search, not usefulness for natural-language queries.
