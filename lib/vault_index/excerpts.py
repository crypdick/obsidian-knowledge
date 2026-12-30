"""Retain the best matching chunks per note until after ranking and filtering."""

from __future__ import annotations

from collections import defaultdict
from itertools import zip_longest
from pathlib import Path

from lib.vault_index.models import Excerpt, Hit
from lib.vault_index.snippets import attach_snippets
from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow

# NOTE: docs/Excerpts.md documents the per-signal and output caps.
MAX_EXCERPTS = 5


class Evidence:
    """Query-local, best-first lists. Never serialize the raw indexed text."""

    def __init__(self) -> None:
        self._vector: dict[str, list[RawSearchRow]] = defaultdict(list)
        self._text: dict[str, list[RawSearchRow]] = defaultdict(list)

    def collect(self, vectors: list[RawSearchRow], keywords: list[RawSearchRow]) -> None:
        """Replace any smaller pool retained from an earlier KNN pass."""
        for rows, groups in ((vectors, self._vector), (keywords, self._text)):
            groups.clear()
            for row in rows:
                if len(groups[row.path]) < MAX_EXCERPTS:
                    groups[row.path].append(row)

    def record(
        self,
        path: str,
        start_line: int,
        end_line: int,
        text: str,
        *,
        text_score: float,
        prioritize: bool = False,
    ) -> None:
        """Collect streaming FTS matches without retaining every matching chunk."""
        if prioritize:
            self._text[path].clear()
        if len(self._text[path]) < MAX_EXCERPTS:
            self._text[path].append(
                RawSearchRow(
                    "", path, "memory", start_line, end_line, text, text_score, text_score=text_score
                )
            )

    def _chunks(self, path: str) -> list[Excerpt]:
        # Alternate signals within each note, not across global ranks. A single
        # chunk retrieved twice keeps both scores but occupies just one slot.
        chunks: dict[tuple[int, int, str], Excerpt] = {}
        for pair in zip_longest(self._text[path], self._vector[path]):
            for row in pair:
                if row is None:
                    continue
                key = row.start_line, row.end_line, row.text
                if key not in chunks:
                    chunks[key] = Excerpt(start_line=row.start_line, end_line=row.end_line, text=row.text)
                if chunks[key].vector_score is None:
                    chunks[key].vector_score = row.vector_score
                if chunks[key].text_score is None:
                    chunks[key].text_score = row.text_score
        return list(chunks.values())

    def attach(self, vault: Path, hits: list[Hit], query: str) -> list[Hit]:
        return [
            attach_snippets(vault, hit, query, self._chunks(str(vault / hit.path)), MAX_EXCERPTS)
            for hit in hits
        ]
