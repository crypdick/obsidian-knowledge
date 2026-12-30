"""Shared vault-index data models.

Kept dependency-light (pydantic only) so both indexer.py and filters.py can
import `Hit` at runtime without an import cycle. beartype resolves forward
references from a module's runtime namespace, so `Hit` must be importable here
rather than only under TYPE_CHECKING.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

SearchMode = Literal["auto", "keyword", "vector", "hybrid", "identifier"]
Fusion = Literal["weighted", "rrf"]

Progress = Callable[[int, int], None]


class IndexBusyError(RuntimeError):
    """Raised when another process is using this vault index."""


class Excerpt(BaseModel):
    start_line: int
    end_line: int
    text: str
    vector_score: float | None = None
    text_score: float | None = None


class SearchDiagnostics(BaseModel):
    timings_ms: dict[str, float] = Field(default_factory=dict)
    pool_size: int = 0
    candidates: dict[str, int] = Field(default_factory=dict)
    pool_saturated: bool = False
    accelerator: str = "exact"


class Hit(BaseModel):
    path: str
    score: float
    weight_applied: float = 1.0
    snippet: str = ""
    identifier_match: bool = Field(default=False, exclude_if=lambda value: not value)
    excerpts: list[Excerpt] = Field(default_factory=list, exclude_if=lambda value: not value)
    heading_boost: float = Field(default=1.0, exclude_if=lambda value: value == 1.0)
    vector_score: float | None = Field(default=None, exclude_if=lambda value: value is None)
    text_score: float | None = Field(default=None, exclude_if=lambda value: value is None)
    vector_rank: int | None = Field(default=None, exclude_if=lambda value: value is None)
    name_rank: int | None = Field(default=None, exclude_if=lambda value: value is None)
    text_rank: int | None = Field(default=None, exclude_if=lambda value: value is None)


class SearchReport(BaseModel):
    """Hits and the retrieval mode used for one query."""

    # NOTE: docs/CLI.md "JSON search output" defines this stdout contract.
    mode: Literal["keyword", "hybrid", "vector", "similar", "identifier"]
    diagnostics: SearchDiagnostics | None = Field(default=None, exclude_if=lambda value: value is None)
    fusion: Fusion | None = Field(default=None, exclude_if=lambda value: value is None)
    degraded_reason: str | None
    hits: list[Hit]
    # Keyword results only: matching indexed notes hidden by the digest filter
    # when it left no hits, e.g. while a rebuild has not reached digest notes.
    outside_digest_matches: int = 0
    warnings: list[str] = Field(default_factory=list)


class ManagedSearchHit(BaseModel):
    path: str
    score: float
    snippet: str


class ManagedSearchReport(BaseModel):
    """Only readable hits, without index diagnostics or hidden hit counts."""

    mode: Literal["keyword", "hybrid", "vector", "similar", "identifier"]
    hits: list[ManagedSearchHit]
