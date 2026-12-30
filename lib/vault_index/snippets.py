"""One-line search snippets read from matching vault notes."""

from __future__ import annotations

import re
from pathlib import Path

from lib.vault_index.index_state import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_TOKENS
from lib.vault_index.models import Excerpt, Hit
from lib.vault_index.vault_files import open_visible_file
from obsidian_knowledge_vendor.memweave.chunking.markdown import chunk_markdown

SNIPPET_MAX_CHARS = 240


def crop_snippet(line: str, terms: list[str]) -> str:
    """Crop a single-line snippet around the earliest query-term match."""
    if len(line) <= SNIPPET_MAX_CHARS:
        return line

    lowered = line.lower()
    positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
    anchor = min(positions) if positions else 0
    start = max(0, anchor - SNIPPET_MAX_CHARS // 3)
    end = start + SNIPPET_MAX_CHARS
    if end > len(line):
        end = len(line)
        start = max(0, end - SNIPPET_MAX_CHARS)
    snippet = line[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(line):
        snippet += "..."
    return snippet


def _preview(text: str, terms: list[str], *, passage: bool = True) -> str:
    """Prefer the strongest literal line; otherwise show the passage in context."""
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if not lines:
        return ""

    def score(line: str) -> tuple[int, int]:
        lowered = line.lower()
        return sum(term in lowered for term in terms), -len(line)

    best = max(lines, key=score)
    if score(best)[0]:
        return crop_snippet(best, terms)
    # No literal anchor. Show both ends so the previous chunk's overlap
    # does not consume the entire preview on a long semantic match.
    full = " ".join(lines) if passage else lines[0]
    if len(full) <= SNIPPET_MAX_CHARS:
        return full
    edge = SNIPPET_MAX_CHARS // 2
    return full[:edge] + "..." + full[-edge:]


def attach_snippets(vault: Path, hit: Hit, query: str, chunks: list[Excerpt], limit: int) -> Hit:
    """Verify indexed ranges against the live note, never displaying superseded text."""
    try:
        with open_visible_file(vault, vault / hit.path) as stream:
            text = stream.read().decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, ValueError):
        return hit

    terms = re.findall(r"[\w-]+", query.lower())
    if not chunks:
        return hit.model_copy(update={"snippet": _preview(text, terms, passage=False)})

    # Replay the indexer's line segmentation: long Markdown lines can span
    # several distinct chunks with identical start/end line numbers.
    current = {
        (chunk.start_line, chunk.end_line, chunk.text)
        for chunk in chunk_markdown(text, DEFAULT_CHUNK_TOKENS, DEFAULT_CHUNK_OVERLAP)
    }
    excerpts: dict[str, Excerpt] = {}
    for chunk in chunks:
        if (chunk.start_line, chunk.end_line, chunk.text) not in current:
            continue
        preview = _preview(chunk.text, terms)
        if preview:
            excerpts.setdefault(preview, chunk.model_copy(update={"text": preview}))
        if len(excerpts) == limit:
            break
    return hit.model_copy(update={"snippet": next(iter(excerpts), ""), "excerpts": list(excerpts.values())})
