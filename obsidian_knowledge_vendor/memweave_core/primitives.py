"""Memweave-compatible query parsing, scores, chunk rows and cache keys."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RawSearchRow:
    """Chunk result. Path identifies the parent record; source identifies the scope."""

    chunk_id: str
    path: str
    source: str
    start_line: int
    end_line: int
    text: str
    score: float
    vector_score: float | None = None
    text_score: float | None = None


_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


# ── Public helpers ────────────────────────────────────────────────────────────


def build_fts_query(raw: str) -> str | None:
    """Convert a raw user query string into a safe FTS5 MATCH expression.

    Algorithm:
    1. Tokenize ``raw`` with a Unicode-aware word regex (letters, digits,
       underscores).  Hyphens, spaces, and punctuation act as separators.
    2. Strip any embedded double-quote characters from each token (FTS5
       uses ``"..."`` for phrase queries — leaving quotes in would break the
       MATCH expression).
    3. Wrap each token in double quotes.
    4. Join with `` AND `` so all tokens must appear in matching chunks.
    5. Return ``None`` if the query yields no tokens (e.g. pure punctuation).

    Args:
        raw: Arbitrary user input, e.g. ``"which database did we pick?"``.

    Returns:
        FTS5 MATCH string, e.g. ``'"which" AND "database" AND "did" AND "we" AND "pick"'``,
        or ``None`` if no tokens were found.

    Examples::

        build_fts_query("hello world")
        # → '"hello" AND "world"'

        build_fts_query("FOO_bar baz-1")
        # → '"FOO_bar" AND "baz" AND "1"'

        build_fts_query("???")
        # → None
    """
    tokens = [t.strip() for t in _TOKEN_RE.findall(raw) if t.strip()]
    if not tokens:
        return None
    # Strip double quotes to avoid breaking FTS5 phrase syntax
    quoted = [f'"{t.replace(chr(34), "")}"' for t in tokens]
    return " AND ".join(quoted)


def bm25_rank_to_score(rank: float) -> float:
    """Convert an FTS5 BM25 rank to a normalized relevance score in [0, 1].

    FTS5's ``bm25()`` function returns **negative** values for matches — a more
    negative rank means a *better* match (higher relevance).  Zero or positive
    values indicate no match or very weak relevance.

    Conversion formula:
    - Non-finite (NaN / ±Inf): return near-zero fallback ``1 / (1 + 999)``.
    - rank < 0 (relevant match):  ``(-rank) / (1 + (-rank))``
      → monotonically increases toward 1 as relevance grows.
    - rank ≥ 0 (no match / weak): ``1 / (1 + rank)``
      → monotonically decreases toward 0.

    Args:
        rank: Raw ``bm25(table)`` value from SQLite.

    Returns:
        Normalized score in (0, 1].

    Examples::

        bm25_rank_to_score(-4.2)   # → ~0.808  (strong match)
        bm25_rank_to_score(-0.5)   # → ~0.333  (weak match)
        bm25_rank_to_score(0.0)    # → 1.0     (neutral — returns 1/(1+0))
        bm25_rank_to_score(float("nan"))  # → ~0.001
    """
    import math

    if not math.isfinite(rank):
        return 1.0 / (1.0 + 999.0)
    if rank < 0:
        relevance = -rank
        return relevance / (1.0 + relevance)
    return 1.0 / (1.0 + rank)


def sha256_text(text: str) -> str:
    """Compute the SHA-256 hex digest of a UTF-8 string.

    Used for:
    - Embedding cache keys (hash of chunk text before API call)
    - Deriving chunk IDs via ``make_chunk_id``
    - Provider config keys via ``make_provider_key``

    Args:
        text: UTF-8 string to hash.

    Returns:
        64-character lowercase hex string.

    Example::

        key = sha256_text("The meeting notes from yesterday...")
        # "7e3b9a..."
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_provider_key(
    provider: str,
    model: str,
    api_base: str | None,
) -> str:
    """Generate a provider config fingerprint for the embedding cache.

    The embedding cache is keyed by (provider, model, provider_key, text_hash).
    ``provider_key`` ensures that two different configurations of the same model
    are treated as separate cache namespaces and their vectors never collide.

    Args:
        provider:   Provider identifier, e.g. ``"litellm"``.
        model:      Model name, e.g. ``"text-embedding-3-small"``.
        api_base:   Custom API base URL, or ``None`` for the default endpoint.

    Returns:
        64-character lowercase hex string.

    Example::

        # Default endpoint
        key1 = make_provider_key("litellm", "text-embedding-3-small", None)

        # Local Ollama endpoint — different key, separate cache namespace
        key2 = make_provider_key("litellm", "nomic-embed-text", "http://localhost:11434")

        assert key1 != key2
    """
    key = f"{provider}:{model}:{api_base or ''}"
    return sha256_text(key)
