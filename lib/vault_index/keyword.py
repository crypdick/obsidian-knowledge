"""Read keyword candidates without loading embeddings or calling the provider."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from lib.vault_index.excerpts import Evidence
from lib.vault_index.models import Hit, IndexBusyError


def sqlite_fts_search(
    vault: Path,
    cache: Path,
    query: str,
    candidate_count: int,
    keep: Callable[[str], bool] = lambda _path: True,
    *,
    path_prefix: str = "",
    evidence: Evidence,
    identifier: re.Pattern[str] | None = None,
) -> tuple[list[Hit], bool]:
    """Return unique eligible notes and whether the candidate pool filled."""
    database = cache / "index.sqlite"
    if not database.exists():
        return [], False

    def run(match_query: str) -> tuple[list[Hit], bool]:
        # A LIMIT before filtering would let repeated or excluded chunks
        # displace eligible notes. Keep each note's strongest score only.
        hits: dict[str, Hit] = {}
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                """
                SELECT path, -bm25(chunks_fts), start_line, end_line, text
                FROM chunks_fts
                WHERE chunks_fts MATCH ? AND instr(path, ?) = 1
                ORDER BY bm25(chunks_fts)
                """,
                (match_query, path_prefix),
            )
            for path, score, start, end, text in rows:
                if not Path(path).is_relative_to(vault):
                    continue
                rel = Path(path).relative_to(vault).as_posix()
                if not keep(rel) or (identifier is not None and not identifier.search(text)):
                    continue
                evidence.record(
                    path,
                    start,
                    end,
                    text,
                    text_score=score,
                    prioritize=identifier is not None and rel not in hits,
                )
                if rel not in hits:
                    hits[rel] = Hit(
                        path=rel,
                        score=100.0 if identifier else round(score, 1),
                        identifier_match=identifier is not None,
                    )
                    if len(hits) == candidate_count:
                        break
        return list(hits.values()), len(hits) == candidate_count

    # Try full FTS syntax first; retry malformed input as literal terms.
    literal = " OR ".join(f'"{term}"' for term in re.findall(r"[\w-]+", query))
    for expr in (f'"{query}"',) if identifier else (query, literal):
        if not expr:
            continue
        try:
            return run(expr)
        except sqlite3.DatabaseError as exc:
            if "database is locked" in str(exc).lower():
                raise IndexBusyError(f"vault index is busy: {exc}") from exc
            if identifier:
                raise
    return [], False
