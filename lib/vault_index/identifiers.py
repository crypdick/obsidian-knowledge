"""Use the FTS index to shortlist chunks, then check punctuation and token boundaries."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from lib.vault_index.excerpts import Evidence
from lib.vault_index.keyword import sqlite_fts_search
from lib.vault_index.models import Hit, SearchDiagnostics, SearchMode
from lib.vault_index.search_budget import measure

# NOTE: docs/CLI.md documents automatic promotion versus explicit lookup.
_KEY = re.compile(
    r"(?<![\w-])(?:[A-Za-z]{2,10}-[0-9]{2,7}|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+){2,})(?![\w-])"
)


def identifier(query: str, mode: SearchMode) -> str | None:
    if mode == "identifier":
        key = query.strip()
        if not re.fullmatch(r"[^\W_]+(?:[_.-][^\W_]+)*", key):
            raise ValueError("identifier mode expects one key, such as TASK-123 or get_user_name")
        return key
    if mode in ("auto", "hybrid"):
        keys: list[str] = _KEY.findall(query)
        if len(keys) == 1:
            return keys[0]
    return None


def promote_identifiers(
    mode: SearchMode,
    query: str,
    candidates: list[Hit],
    vault: Path,
    cache: Path,
    prefix: str,
    limit: int,
    keep: Callable[[str], bool],
    evidence: Evidence,
    diagnostics: SearchDiagnostics,
) -> list[Hit]:
    key = identifier(query, mode)
    if key is None:
        return candidates
    with measure(diagnostics.timings_ms, "identifier"):
        exact, full = sqlite_fts_search(
            vault,
            cache,
            key,
            limit,
            keep,
            path_prefix=prefix,
            evidence=evidence,
            identifier=re.compile(rf"\b{re.escape(key)}\b", re.IGNORECASE),
        )
    diagnostics.candidates["identifier"] = len(exact)
    diagnostics.pool_saturated |= full
    if mode == "identifier":
        diagnostics.accelerator = "fts5"
        diagnostics.pool_size = limit
    paths = {hit.path for hit in exact}
    return exact + [hit for hit in candidates if hit.path not in paths]
