"""Dependency-free discovery rules for the vault doctor, listing and gardener."""

# Shared discovery exclusions; raw filesystem tools retain their separate access contract.
VISIBLE_EXCLUDED_NAMES = frozenset({"node_modules", "_sources", "venv", "__pycache__"})


def visible_name(name: str) -> bool:
    return not name.startswith(".") and name not in VISIBLE_EXCLUDED_NAMES and ".sync-conflict-" not in name
