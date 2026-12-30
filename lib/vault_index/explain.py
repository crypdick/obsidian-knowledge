"""Human-readable search evidence, using the same fields as MCP and JSON."""

from __future__ import annotations

from lib.vault_index.models import Hit, SearchReport


def _signals(
    vector: float | None, text: float | None, vector_rank: int | None = None, text_rank: int | None = None
) -> str:
    signals = []
    for label, score, rank in (("vector", vector, vector_rank), ("keyword", text, text_rank)):
        if score is not None:
            suffix = f" (rank {rank})" if rank is not None else ""
            signals.append(f"{label} {score:.5g}{suffix}")
    return " · ".join(signals)


def _explain_hit(hit: Hit) -> list[str]:
    lines = [f"{hit.score:6.1f}  {hit.path}"]
    signals = _signals(hit.vector_score, hit.text_score, hit.vector_rank, hit.text_rank)
    if hit.identifier_match:
        signals = "exact identifier"
    if hit.name_rank is not None:
        signals = " · ".join(filter(None, (signals, f"name (rank {hit.name_rank})")))
    if signals:
        lines.append(f"        {signals}")
    lines.append(f"        heading x{hit.heading_boost:g} · path x{hit.weight_applied:g}")
    for excerpt in hit.excerpts:
        sources = _signals(excerpt.vector_score, excerpt.text_score)
        location = f"lines {excerpt.start_line}-{excerpt.end_line}"
        if sources:
            location += f" · {sources}"
        lines.append(f"        {location}: {excerpt.text}")
    if not hit.excerpts and hit.snippet:
        lines.append(f"        {hit.snippet}")
    return lines


def explain_search(report: SearchReport) -> str:
    lines = [f"Mode: {report.mode}"]
    if report.fusion:
        # NOTE: docs/configuration.md defines both scoring methods.
        rule = {
            "rrf": "each matching list contributes 50 x 61 / (60 + rank)",
            "weighted": "70% vector + 30% keyword, scaled by 100",
        }
        lines.append(f"Fusion: {report.fusion} ({rule[report.fusion]}; then heading and path weights)")
    if report.degraded_reason:
        lines.append(f"Fallback: {report.degraded_reason}")
    if details := report.diagnostics:
        lines.append(f"Retrieval: {details.accelerator}")
        counts = [f"{key}={value}" for key, value in details.candidates.items()]
        if details.pool_size:
            counts.append(f"pool={details.pool_size}")
        if counts:
            lines.append("Candidates: " + " · ".join(counts))
        if details.pool_saturated:
            lines.append("Candidate limit reached; more matches may exist.")
        if details.timings_ms:
            lines.append(
                "Time (ms): " + " · ".join(f"{key}={ms:.1f}" for key, ms in details.timings_ms.items())
            )
    for hit in report.hits:
        lines.extend(_explain_hit(hit))
    if not report.hits:
        lines.append("(no results)")
    return "\n".join(lines)
