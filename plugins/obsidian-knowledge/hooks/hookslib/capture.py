"""Selective durable-knowledge capture policy shared by Stop-hook adapters."""

from __future__ import annotations

import hashlib
import os

from .friction import PAPERCUT_NUDGE
from .stop_hook import capture_debounce, emit_block, read_input
from .vault_config import load_vault_roots, matching_vault_root


def capture_session_key(session_id: object) -> str | None:
    """Return a stable opaque key for same-session changelog reuse."""
    if not session_id:
        return None
    return hashlib.sha256(str(session_id).encode()).hexdigest()[:10]


def resolve_capture_vault(cwd: str) -> str | None:
    """Resolve an unambiguous configured vault for a capture decision.

    Capture normally runs from a code repository outside the vault. Prefer the
    containing configured vault when cwd is inside one; otherwise use the sole
    configured vault. Multiple configured vaults require cwd containment so the
    hook never guesses a write destination.
    """
    vault_roots = load_vault_roots()
    containing = matching_vault_root(cwd, vault_roots)
    if containing is not None:
        return containing
    if len(vault_roots) == 1:
        return vault_roots[0]
    return None


def build_reason(vault_root: str, session_key: str | None = None) -> str:
    """Return the single end-of-session capture decision prompt."""
    changelog_dir = os.path.join(vault_root, "Utility", "obsidian-knowledge", "changelog")
    fragment = (
        f"Reuse the fragment matching `*-session-{session_key}.md` or create one with that suffix."
        if session_key
        else "Reuse this session's fragment or create one."
    )
    return (
        "Since the last review (or session start), what new evidence, decision, research "
        "or fixable friction would change future work? Skip progress and already captured material. "
        f"{PAPERCUT_NUDGE}\n\n"
        "If nothing qualifies, return no visible response whatsoever, including acknowledgments. "
        "Do not search or read the vault.\n\n"
        "Otherwise, search the vault for existing coverage. Prefer updating it. Follow the "
        "obsidian-knowledge skill's operational notes, including how to fix stale instructions.\n\n"
        f"If a changelog entry is warranted, look in `{changelog_dir}/`. "
        f"{fragment} Do not edit a shared changelog index."
    )


def run() -> int:
    """Emit a rate-limited capture reminder in a configured vault."""
    payload = read_input()
    vault_root = resolve_capture_vault(os.getcwd())
    if vault_root is None:
        return 0
    if capture_debounce(payload):
        return 0
    emit_block(build_reason(vault_root, capture_session_key(payload.get("session_id"))))
    return 0


def main() -> int:
    """Optional context must not break host when input or storage is unavailable."""
    try:
        return run()
    except Exception:  # allow: exception-handling  (optional lifecycle hook boundary)
        return 0
