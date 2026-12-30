# allow: file-length  (CLI surface; decomposition tracked in docs/QUALITY.md)
"""CLI entry points for obsidian-knowledge tooling."""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from types import FrameType
from typing import Annotated, Any, get_args

import yaml
from pydantic import BaseModel, Field, TypeAdapter
from vault_preferences import load_preferences, preferences_path
from vault_registry import read_registry, registry_path

from lib.vault_index import mcp_client
from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.cli_vault import add_vault_commands, render_listing, run_vault_command
from lib.vault_index.freshness import read_freshness
from lib.vault_index.index_generations import active_cache
from lib.vault_index.models import Hit, IndexBusyError, SearchMode, SearchReport
from lib.vault_index.registration import existing_vault, register_vault
from lib.vault_index.search_budget import command_deadline
from lib.vault_index.search_budget import search_ttl_seconds as search_ttl_seconds
from lib.vault_index.vault_files import ExpectedDigest, read_vault_file, write_vault_file


class ReindexProgress:
    """Render operation and embedding counts on a single terminal line."""

    def __init__(self) -> None:
        self.last_update = 0.0
        self.line_width = 0
        self.embedding_shown = False

    def __call__(self, done: int, total: int) -> None:
        now = time.monotonic()
        if not self.embedding_shown and done and done < total and now - self.last_update < 0.1:
            return
        width = 30
        filled = width * done // total if total else width
        self._render(f"Reindexing: [{'#' * filled}{'-' * (width - filled)}] {done}/{total} operations", now)
        self.embedding_shown = False

    def embedding(self, ready: int, total: int, cached: int) -> None:
        now = time.monotonic()
        if cached < ready < total and now - self.last_update < 0.1:
            return
        self._render(f"Embedding note: {ready}/{total} chunks ready ({cached} cached)", now)
        self.embedding_shown = True

    def _render(self, status: str, now: float) -> None:
        print(f"\r{status.ljust(self.line_width)}", end="", file=sys.stderr, flush=True)
        self.line_width = len(status)
        self.last_update = now

    def close(self) -> None:
        if self.line_width:
            print(file=sys.stderr, flush=True)


DEFAULT_VAULT_INDEX_TEMPLATE = """
# Vault index config — drives memweave retrieval, filtering, and weighting.
# Path patterns are Python regexes evaluated against vault-relative paths.
vault_index:
  # What gets embedded at index time. Skipped paths are invisible to vault_search.
  index:
    allow_regex: []
    deny_regex:
      - "^Journal/"
      - "^Inbox/"
      - "^_sources/"
      - "^\\\\.obsidian/"
      - "^\\\\.config/"
      - "^\\\\.stversions/"
      - "^\\\\.trash/"
      - "^Utility/obsidian-knowledge/cache/"

  # What surfaces in default prefetch digest. Subset of indexed.
  digest:
    allow_regex:
      - "^wiki/"
      - "^.+/convos/"
    deny_regex: []

  # Score multipliers (longest-regex-match wins) applied before top-K truncation.
  weights:
    - regex: "^wiki/"
      multiplier: 1.5
    - regex: "^.+/convos/"
      multiplier: 1.3
    - regex: "^Utility/obsidian-knowledge/changelog/"
      multiplier: 0.6

  default_weight: 1.0
  top_k: 5
  # min_score: null  # uncomment to set a hard cutoff
"""


class _WriterConfig(BaseModel):
    vaults: list[Path] = Field(default_factory=list)
    write_command: (
        Annotated[list[Annotated[str, Field(strict=True, min_length=1)]], Field(min_length=1)] | None
    ) = None


# Extra time past the signal-based deadline before the watchdog hard-exits.
# Lets the clean SIGALRM/unwind path win when it can; the watchdog only fires
# when the work is wedged in a C call the signal cannot interrupt.
_HARD_TIMEOUT_GRACE_SECONDS = 5
# NOTE: docs/CLI.md "Reindex deadlines" documents both grace periods.
# A separate process SIGKILLs this one if even the watchdog thread cannot run,
# e.g. a C extension blocking while it holds the GIL. It stops polling once its
# parent exits, so it never signals a reused PID.
_KILL_GRACE_SECONDS = 5
_KILLER = (
    "import os, sys, time\n"
    "pid, label = int(sys.argv[1]), sys.argv[3]\n"
    "deadline = time.monotonic() + float(sys.argv[2])\n"
    "while os.getppid() == pid:\n"
    "    if time.monotonic() >= deadline:\n"
    "        sys.stderr.write(f'{label}: killed after {sys.argv[2]}s; the process could not exit itself\\n')\n"
    "        os.kill(pid, 9)\n"
    "        break\n"
    "    time.sleep(0.2)\n"
)


class SearchTimeoutError(TimeoutError):
    """Raised when a CLI search exceeds its process-level TTL."""


@contextlib.contextmanager
def search_ttl(seconds: int | None, *, label: str = "search") -> Iterator[None]:
    """Bound CLI searches so stuck retrieval cannot leave orphaned processes.

    Two lines of defense:

    1. ``signal.alarm`` raises :class:`SearchTimeoutError` at the deadline —
       clean and catchable, but only on the main thread and only between Python
       bytecodes.  It cannot interrupt a long C-extension call (e.g. a hung TLS
       read inside an embedding HTTP request), because the pending signal is
       only serviced once control returns to the interpreter.
    2. A daemon watchdog thread force-exits the process a few seconds past the
       deadline if the clean path did not unwind.  This prevents orphaned
       reindex processes from piling up (observed: 255 stuck processes
       accumulating from the hourly cron because a C-level SSL read swallowed
       the SIGALRM and ``--timeout-seconds`` silently never fired).
    3. A watchdog thread still needs the GIL. A tiny separate process SIGKILLs
       this one a few seconds later, so a C call blocking while holding the GIL
       cannot keep the index lock past its deadline.
    """
    if not seconds or seconds <= 0:
        yield
        return

    cancel = threading.Event()

    def _watchdog() -> None:
        if not cancel.wait(seconds + _HARD_TIMEOUT_GRACE_SECONDS):
            sys.stderr.write(
                f"{label}: hard timeout after "
                f"{seconds + _HARD_TIMEOUT_GRACE_SECONDS}s — signal-based "
                "timeout did not fire (likely stuck in a C call); force-exiting "
                "to avoid an orphaned process\n"
            )
            sys.stderr.flush()
            os._exit(124)

    watchdog = threading.Thread(target=_watchdog, name="search-ttl-watchdog", daemon=True)
    watchdog.start()
    kill_after = seconds + _HARD_TIMEOUT_GRACE_SECONDS + _KILL_GRACE_SECONDS
    killer = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", _KILLER, str(os.getpid()), str(kill_after), label],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )

    use_alarm = hasattr(signal, "SIGALRM")
    previous_handler = None
    previous_alarm = 0
    if use_alarm:
        previous_handler = signal.getsignal(signal.SIGALRM)
        previous_alarm = signal.alarm(0)

        def _raise_timeout(_signum: int, _frame: FrameType | None) -> None:
            raise SearchTimeoutError(f"{label} exceeded {seconds}s TTL")

        signal.signal(signal.SIGALRM, _raise_timeout)
        signal.alarm(seconds)

    try:
        yield
    finally:
        cancel.set()
        killer.kill()
        killer.wait()
        if use_alarm:  # pragma: no branch  # generator-exit arc is not executable
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)
            if previous_alarm:  # pragma: no branch  # generator-exit arc is not executable
                signal.alarm(previous_alarm)


def default_cache_dir_for_vault(vault_root: Path) -> Path:
    """Compatibility entry point; shared locator owns cache identity."""
    return default_cache_dir(vault_root)


def vaults_config_path() -> Path:
    """Return the canonical host registry path."""
    return registry_path()


def load_configured_vaults(config_path: Path | None = None) -> list[Path]:
    """Return configured vault roots in order."""
    data = read_registry(config_path or vaults_config_path())
    return [Path(root).expanduser().resolve() for root in data.get("vaults", [])]


def resolve_vault(vault: Path | None, cwd: Path | None = None) -> Path:
    """Resolve the vault for a command.

    Precedence:
    1. explicit --vault
    2. configured vault containing cwd
    3. first configured vault
    """
    # NOTE: docs/CLI.md, First run, and skills/vault-organizer/lib/multi-vault.md
    # document this shared selection order, including gardener commands.
    if vault is not None:
        return existing_vault(vault)

    cwd = (cwd or Path.cwd()).expanduser().resolve()
    configured = load_configured_vaults()
    if not configured:
        raise ValueError("no configured vault")
    for root in configured:
        try:
            cwd.relative_to(root)
        except ValueError:
            continue
        return existing_vault(root)
    return existing_vault(configured[0])


def format_remember_candidates(hits: list[Hit]) -> str:
    """Format scored candidate homes for a memory."""
    if not hits:
        return "Potential homes:\n(no candidates)"
    lines = ["Potential homes:"]
    lines.extend(f"{hit.score:6.1f}  {hit.path}" for hit in hits)
    return "\n".join(lines)


def format_search_hits(hits: list[Hit]) -> str:
    """Format vault search hits with an optional snippet under each path."""
    lines: list[str] = []
    for hit in hits:
        lines.append(f"{hit.score:6.1f}  {hit.path}")
        if hit.snippet:
            lines.append(f"      {hit.snippet}")
    return "\n".join(lines)


DEFAULT_DOCTOR_QUERIES = (
    "knowledge-base",
    "automated-systems-review",
)


def run_search_doctor(
    *,
    vault: Path,
    cache: Path,
    idx: Any,
    queries: list[str] | tuple[str, ...] = DEFAULT_DOCTOR_QUERIES,
    top_k: int = 3,
    override_digest_filter: bool = True,
    show_locations: bool = True,
) -> tuple[int, str]:
    """Run a concise live vault-search health check.

    Returns ``(exit_code, text)`` so the CLI and tests share exactly the same
    verdict. Exit 0 means the index has rows and every known-hit query returned
    at least one result. Exit 2 means the index is empty/unreadable or a
    known-hit query returned no hits.
    """
    lines = ["obsidian-knowledge search doctor"]
    if show_locations:
        lines.extend((f"vault: {vault}", f"cache: {cache}"))
    ok = True
    try:
        rows = idx.row_count()
    except SearchTimeoutError:
        raise
    except Exception as exc:  # pragma: no cover  # allow: exception-handling
        rows = None
        ok = False
        lines.append(f"rows: ERROR ({type(exc).__name__}: {exc})")
    else:
        lines.append(f"rows: {rows}")
        if rows <= 0:
            ok = False

    vector_status = getattr(idx, "vector_status", "unknown")
    vector_enabled = bool(getattr(idx, "_vector_enabled", False))
    vector_label = "enabled" if vector_enabled else "degraded"
    lines.append(f"vector: {vector_label} ({vector_status})")

    for warning in read_freshness(vault).warnings:
        lines.append(f"warning: {warning}")
    for query in queries:
        lines.append(f"query: {query}")
        try:
            hits = idx.search(
                query,
                top_k=top_k,
                override_digest_filter=override_digest_filter,
            )
        except SearchTimeoutError:
            raise
        except Exception as exc:  # pragma: no cover  # allow: exception-handling
            ok = False
            lines.append(f"  hits: ERROR ({type(exc).__name__}: {exc})")
            continue
        lines.append(f"  hits: {len(hits)}")
        if not hits:
            ok = False
            continue
        top = hits[0]
        lines.append(f"  top: {top.path} ({top.score})")

    lines.append(f"status: {'PASS' if ok else 'FAIL'}")
    return (0 if ok else 2), "\n".join(lines)


def hook_script_path(name: str) -> Path:
    """Return the packaged path for an existing hook script."""
    package_root = Path(__file__).resolve().parents[2]
    script = package_root / "hooks" / name
    if not script.exists():
        raise FileNotFoundError(f"hook script not found: {script}")
    return script


def package_root() -> Path:
    """Return the installed package root that contains bundled assets."""
    return Path(__file__).resolve().parents[2]


def run_hook_entrypoint(event: str, kind: str | None = None) -> int:
    """Dispatch private hook entry points to the existing hook scripts."""
    scripts = {
        ("post-tool-use", "reflect-nudge"): "reflect-nudge.py",
        ("session-start", "recall-init"): "recall-init.py",
        ("stop", "capture-session"): "capture-session.py",
        ("stop", "nudge-index-sync"): "nudge-index-sync.py",
    }
    effective_kind = kind
    if effective_kind is None:
        defaults = {
            "post-tool-use": "reflect-nudge",
            "session-start": "recall-init",
        }
        effective_kind = defaults.get(event)
    if effective_kind is None:
        print(f"error: unsupported hook event/kind: {event}/{kind}", file=sys.stderr)
        return 2
    script_name = scripts.get((event, effective_kind))
    if script_name is None:
        print(f"error: unsupported hook event/kind: {event}/{kind}", file=sys.stderr)
        return 2
    script = hook_script_path(script_name)
    payload = sys.stdin.read()
    proc = subprocess.run(
        [sys.executable, str(script)],
        input=payload,
        text=True,
        capture_output=True,
        cwd=Path.cwd(),
        check=False,
    )
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def init_vault_index(yaml_path: Path) -> None:
    """Add a `vault_index:` section template to shared preferences.

    No-op if the section already exists. Preserves any other sections.
    """
    if yaml_path.exists():
        try:
            existing = load_preferences(yaml_path)
        except yaml.YAMLError as exc:
            print(f"error: malformed YAML in {yaml_path}: {exc}", file=sys.stderr)
            sys.exit(1)
        if "vault_index" in existing.root:
            print(f"vault_index section already present in {yaml_path}; not modified.")
            return
        with yaml_path.open("a") as f:
            f.write("\n" + DEFAULT_VAULT_INDEX_TEMPLATE)
    else:
        yaml_path.parent.mkdir(parents=True, exist_ok=True)
        yaml_path.write_text(DEFAULT_VAULT_INDEX_TEMPLATE)
    print(f"Wrote vault_index template to {yaml_path}")


def setup(vault: Path, *, skip_claude_plugin: bool = False, skip_guards: bool = False) -> None:
    """First-time setup: register vault, install claude plugin, initial reindex."""
    import shutil

    from lib.vault_index.config import load_config
    from lib.vault_index.index_worker import foreground_reindex

    vault = existing_vault(vault)
    load_config()
    # 1. Validate and atomically update vaults.yaml.
    vaults_yaml = vaults_config_path()
    vault_str = str(vault)
    if register_vault(vault, vaults_yaml):
        print(f"vaults.yaml: registered {vault_str} in {vaults_yaml}")
    else:
        print(f"vaults.yaml: {vault_str} already registered")

    # NOTE: docs/hooks.md documents default guard installation and its opt-out.
    if not skip_guards:
        from lib.vault_index.guard_install import install_rules

        print(f"i-insist rules: {install_rules(Path.home())}")

    # 2. Claude plugin install (skip if claude not on PATH)
    if skip_claude_plugin:
        print("claude: plugin install skipped (--skip-claude-plugin)")
    elif shutil.which("claude") is None:
        print("claude: not found on PATH — skipping plugin install")
    else:
        for cmd in [
            ["claude", "plugin", "marketplace", "add", "crypdick/obsidian-knowledge"],
            ["claude", "plugin", "install", "obsidian-knowledge@obsidian-knowledge"],
        ]:
            print(f"running: {' '.join(cmd)}")
            subprocess.run(cmd, check=True, timeout=120)

    # 3. Initial reindex
    print(f"\nreindexing {vault_str} (may take a minute on first run)…")
    try:
        stats = foreground_reindex(vault)
    except IndexBusyError:
        print("reindex: another index operation in progress; skipping")
        return
    print(f"Indexed: {stats.indexed}, Skipped: {stats.skipped}, Deleted: {stats.deleted}")

    print("\nSetup complete.")


def run_papercut(
    *, vault: Path, description: str, parser: argparse.ArgumentParser, repository: str | None = None
) -> int:
    """Record a papercut without loading the search/indexing stack."""
    from lib.vault_index.papercuts import record_papercut

    try:
        record = record_papercut(vault, description, repository=repository)
    except OSError as exc:
        print(f"papercut: could not complete vault log write: {exc}", file=sys.stderr)
        if exc.errno in {errno.EROFS, errno.EACCES, errno.EPERM}:
            print(
                f"papercut: vault write access is required under {vault}, including the log's directory "
                "and lock file. In a sandbox, retry through the host's approved permission mechanism. "
                "If access is unavailable, report the logging failure once and continue the original task; "
                "do not recursively log this failure.",
                file=sys.stderr,
            )
        return 1
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Logged papercut: {record.path.relative_to(vault)}")
    return 0


def run_host_write_command(command: str, repository: str | None, vault: Path | None) -> int | None:
    """Delegate host note mutations without changing their caller's identity."""
    if command not in {
        "write",
        "patch",
        "append",
        "copy",
        "create-from-template",
        "mkdir",
        "papercut",
        "garden",
    }:
        return None
    # NOTE: docs/configuration.md, Host writer command: preserve stdin and cwd;
    # never fall back to creating notes as a different identity after failure.
    writer = _WriterConfig.model_validate(read_registry(vaults_config_path()))
    if writer.write_command is None:
        return None
    selected = resolve_vault(vault)
    if selected not in [root.expanduser().resolve() for root in writer.vaults]:
        return None
    arguments = sys.argv[2:] if sys.argv[1:2] == ["--local"] else sys.argv[1:]
    metadata: list[str] = []
    if vault is None:
        metadata.extend(("--vault", str(selected)))
    if command == "papercut" and repository is None:
        from lib.vault_index.papercuts import papercut_repository

        metadata.extend(("--repository", papercut_repository(Path.cwd())))
    separator = arguments.index("--") if "--" in arguments else len(arguments)
    arguments = [*arguments[:separator], *metadata, *arguments[separator:]]
    return subprocess.run([*writer.write_command, *arguments], stdin=sys.stdin, check=False).returncode


def run_vault_file_command(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> int:
    """Run the lightweight read/write commands without loading the indexer."""
    try:
        vault = resolve_vault(args.vault)
        if args.cmd == "read":
            sys.stdout.buffer.write(read_vault_file(vault, args.path))
            return 0
        target = write_vault_file(
            vault,
            args.path,
            sys.stdin.buffer.read(),
            replace=args.replace,
            expected_sha256=args.expected_sha256,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Wrote and verified: {target}", flush=True)
    index_written_file(vault, target.relative_to(vault).as_posix())
    return 0


def index_written_file(vault: Path, rel_path: str) -> None:
    """Queue a changed note; writes never wait for embedding work."""
    from lib.vault_index.index_worker import enqueue_paths

    try:
        enqueue_paths(vault, [rel_path])
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"index: notification failed ({exc}); next scan will reconcile", file=sys.stderr)


def run_retrieval_command(args: argparse.Namespace) -> int:
    """Initialize and query inside the caller's whole-command deadline."""
    from lib.vault_index.config import load_config
    from lib.vault_index.indexer import Indexer, default_cache_dir

    vault = resolve_vault(args.vault)
    cfg = load_config()
    cache = active_cache(default_cache_dir(vault))
    if cache is None:
        raise ValueError("vault index absent; run obsidian-knowledge reindex")
    explain = bool(getattr(args, "explain", False))
    mode: SearchMode = getattr(args, "mode", None) or "auto"
    if getattr(args, "similar", False):
        from lib.vault_index.similar import similar_notes

        result = similar_notes(
            vault,
            cache,
            cfg,
            args.query,
            top_k=args.top_k,
            path=args.path,
            all_paths=args.all,
            explain=explain,
        )
        result.warnings = read_freshness(vault).warnings
        return render_search(args, result)
    idx = Indexer(
        vault_root=vault, cache_dir=cache, config=cfg, vector_enabled=mode not in ("keyword", "identifier")
    )
    if args.cmd == "doctor":
        code, report = run_search_doctor(
            vault=vault,
            cache=cache,
            idx=idx,
            queries=args.queries or DEFAULT_DOCTOR_QUERIES,
            top_k=args.top_k,
            override_digest_filter=not args.digest_only,
            show_locations=not getattr(args, "no_host_paths", False),
        )
        print(report)
        return code
    if not idx.vector_enabled and mode == "auto":
        print(f"# search ranking degraded ({idx.vector_status})", file=sys.stderr)
    query = args.query if args.cmd == "search" else args.memory
    result = idx.search_report(
        query,
        top_k=args.top_k,
        override_digest_filter=args.all,
        path=getattr(args, "path", None),
        mode=mode,
        explain=explain,
    )
    result.warnings = read_freshness(vault).warnings
    return render_search(args, result)


def render_search(args: argparse.Namespace, result: SearchReport) -> int:
    for warning in result.warnings:
        print(f"# {warning}", file=sys.stderr)
    if result.outside_digest_matches:
        count = result.outside_digest_matches
        noun = "note" if count == 1 else "notes"
        print(f"# {count} matching {noun} outside the default digest; rerun with --all", file=sys.stderr)
    if args.cmd == "search" and getattr(args, "json", False):
        print(result.model_dump_json())
    elif getattr(args, "explain", False):
        from lib.vault_index.explain import explain_search

        print(explain_search(result))
    elif args.cmd == "remember":
        print(format_remember_candidates(result.hits))
    else:
        print(format_search_hits(result.hits) if result.hits else "(no results)")
    return 0


def positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def build_parser() -> argparse.ArgumentParser:
    """Build the public CLI command parser."""
    parser = argparse.ArgumentParser(prog="obsidian-knowledge")
    parser.add_argument("--local", action="store_true", help="Bypass client.yaml for this command")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_setup = sub.add_parser(
        "setup",
        help="First-time setup: register vault, install claude plugin, initial reindex",
    )
    p_setup.add_argument("--vault", type=Path, required=True, help="Vault root path")
    p_setup.add_argument("--skip-claude-plugin", action="store_true", help="Skip Claude plugin installation")
    p_setup.add_argument(
        "--skip-guards",
        action="store_true",
        help="Do not install i-insist, global hooks, or vault guard rules",
    )
    p_setup.add_argument(
        "--timeout-seconds", type=int, default=300, help="Whole-command deadline (default: 300)"
    )

    sub.add_parser(
        "init-vault-index",
        help="Add vault_index defaults to shared preferences",
    )

    p_read = sub.add_parser("read", help="Read exact bytes from a vault-relative file")
    p_read.add_argument("path", type=Path, help="Path relative to the vault root")
    p_read.add_argument("--vault", type=Path, default=None, help="Vault root")

    p_write = sub.add_parser(
        "write",
        help="Atomically write stdin to a vault-relative file and verify final bytes",
    )
    p_write.add_argument("path", type=Path, help="Path relative to the vault root")
    p_write.add_argument("--expected-sha256", type=TypeAdapter(ExpectedDigest).validate_python)
    p_write.add_argument("--vault", type=Path, default=None, help="Vault root")
    p_write.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing file; new files are create-only by default",
    )

    p_reindex = sub.add_parser("reindex", help="Run a full re-index of the vault")
    p_reindex.add_argument("--vault", type=Path, default=None)
    p_reindex.add_argument("--force", action="store_true")
    p_reindex.add_argument(
        "--path",
        action="append",
        dest="paths",
        help="Index only this vault-relative file; may be repeated. Exits 3 when deferred.",
    )
    p_reindex.add_argument(
        "--timeout-seconds",
        type=int,
        default=None,
        help="Abort reindex if it exceeds this many seconds.",
    )

    p_worker = sub.add_parser("index-worker", help="Watch and index settled files; periodically reconcile")
    p_worker.add_argument("--vault", type=Path, default=None)
    p_worker.add_argument("--quiet-seconds", type=positive_int, default=30)
    p_worker.add_argument("--scan-seconds", type=positive_int, default=3600)

    p_search = sub.add_parser("search", help="Search the vault index")
    p_search.add_argument("query", help="Free-text query or, with --similar, a vault-relative note path")
    modes = p_search.add_mutually_exclusive_group()
    modes.add_argument(
        "--mode",
        choices=get_args(SearchMode),
        help="Force retrieval mode; identifier requires one literal key, auto allows keyword fallback",
    )
    p_search.add_argument(
        "--explain",
        action="store_true",
        default=None,
        help="Show ranking signals, matched passages, candidate limits and timings",
    )
    modes.add_argument(
        "--similar", action="store_true", default=None, help="Find related notes using cached vectors"
    )
    p_search.add_argument("--vault", type=Path, default=None)
    p_search.add_argument(
        "--path", metavar="DIR", help="Search only this vault-relative directory and its subdirectories"
    )
    p_search.add_argument("--top-k", type=positive_int, default=None)
    p_search.add_argument(
        "--json", action="store_true", help="Print hits and retrieval mode as one JSON object"
    )
    p_search.add_argument(
        "--all",
        action="store_true",
        help="Override digest filter (include paths normally hidden from prefetch).",
    )

    p_remember = sub.add_parser(
        "remember",
        help="Print scored candidate homes for a memory; does not write files",
    )
    p_remember.add_argument("memory", help="Memory text to place")
    p_remember.add_argument("--vault", type=Path, default=None)
    p_remember.add_argument("--top-k", type=positive_int, default=None)
    p_remember.add_argument(
        "--all",
        action="store_true",
        help="Override digest filter (include paths normally hidden from prefetch).",
    )

    p_papercut = sub.add_parser(
        "papercut",
        help="Record avoidable or fixable workflow friction, not transient or upstream noise; "
        "does not diagnose or change anything",
    )
    p_papercut.add_argument("description", help="What caused friction; quote multi-word descriptions")
    p_papercut.add_argument("--vault", type=Path, default=None, help="Vault root")
    p_papercut.add_argument("--repository", default=None, help=argparse.SUPPRESS)

    p_doctor = sub.add_parser(
        "doctor",
        help="Run a live vault-search health check with known-hit queries",
    )
    p_doctor.add_argument("--vault", type=Path, default=None)
    p_doctor.add_argument(
        "--query",
        action="append",
        dest="queries",
        help="Known-hit query to test; may be repeated.",
    )
    p_doctor.add_argument("--top-k", type=positive_int, default=3)
    p_doctor.add_argument(
        "--digest-only",
        action="store_true",
        help="Apply the normal digest filter instead of searching all indexed paths.",
    )

    p_doctor.add_argument("--no-host-paths", action="store_true", help=argparse.SUPPRESS)

    p_rules = sub.add_parser("install-rules", help="Install i-insist and provider-owned vault rules")
    p_rules.add_argument("--global", dest="global_scope", action="store_true", help="Install in ~/.i-insist")

    p_hook = sub.add_parser("_hook", help=argparse.SUPPRESS)
    hook_sub = p_hook.add_subparsers(dest="hook_event", required=True)
    for name in ("post-tool-use", "session-start", "stop"):
        p = hook_sub.add_parser(name, help=argparse.SUPPRESS)
        p.add_argument("--kind", default=None)

    add_vault_commands(sub.add_parser)
    sub.add_parser("garden", help="audit and repair vault structure, links and reports")
    return parser


def remote_command(args: argparse.Namespace, config: mcp_client.ClientConfig) -> int:
    if args.vault is not None:
        raise ValueError("MCP uses a fixed vault; omit --vault or run with --local")
    if args.cmd == "list":
        return render_listing(args, lambda: mcp_client.call(config, args))
    result = mcp_client.call(config, args)
    if args.cmd in {"search", "remember"}:
        report = SearchReport.model_validate(result)
        if report.degraded_reason:
            print(f"# search ranking degraded ({report.degraded_reason})", file=sys.stderr)
        return render_search(args, report)
    return mcp_client.render(args, result)


def main() -> int:
    local = sys.argv[1:2] == ["--local"]
    argv = sys.argv[2:] if local else sys.argv[1:]
    if argv[:1] == ["garden"]:
        from gardener.cli import NATIVE_READS, remote_args

        if not local and (client := mcp_client.client_config()):
            return remote_command(remote_args(argv[1:]), client)
        selection = argparse.ArgumentParser(add_help=False)
        selection.add_argument("--vault", type=Path, default=None)
        selected, _ = selection.parse_known_args(argv[1:])
        delegated = (
            None
            if len(argv) > 1 and argv[1] in NATIVE_READS
            else run_host_write_command("garden", None, selected.vault)
        )
        if delegated is not None:
            return delegated
        from gardener.cli import main as garden_main

        return garden_main(argv[1:])

    parser = build_parser()
    args = parser.parse_args()
    if (
        not args.local
        and args.cmd
        not in {
            "setup",
            "install-rules",
            "init-vault-index",
            "index-worker",
            "_hook",
        }
        and (client := mcp_client.client_config())
    ):
        del args.local
        return remote_command(args, client)

    delegated = run_host_write_command(
        args.cmd, getattr(args, "repository", None), getattr(args, "vault", None)
    )
    if delegated is not None:
        return delegated

    if args.cmd == "index-worker":
        import asyncio

        from lib.vault_index.index_worker import IndexWorker

        worker = IndexWorker(
            resolve_vault(args.vault), quiet_seconds=args.quiet_seconds, scan_seconds=args.scan_seconds
        )
        asyncio.run(worker.run())
        return 0

    if getattr(args, "vault_operation", False):
        return run_vault_command(args, resolve_vault(args.vault))
    return run_command(args, parser)


def run_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run an already-parsed command after host write delegation."""
    if args.cmd == "setup":
        with search_ttl(args.timeout_seconds, label="setup"):
            setup(
                args.vault,
                skip_claude_plugin=args.skip_claude_plugin,
                skip_guards=args.skip_guards,
            )
    elif args.cmd == "install-rules":
        from lib.vault_index.guard_install import install_rules

        try:
            path = install_rules(Path.home() if args.global_scope else Path.cwd())
        except (OSError, subprocess.CalledProcessError) as exc:
            print(
                f"i-insist setup failed: {exc}. Install or upgrade i-insist, enable its hooks, then retry.",
                file=sys.stderr,
            )
            return 2
        print(f"Installed i-insist rules: {path}")
    elif args.cmd == "_hook":
        return run_hook_entrypoint(args.hook_event, kind=args.kind)
    elif args.cmd == "init-vault-index":
        init_vault_index(preferences_path())
    elif args.cmd in {"read", "write"}:
        return run_vault_file_command(args, parser)
    elif args.cmd == "reindex":
        return run_reindex(args)
    elif args.cmd == "papercut":
        return run_papercut(
            vault=resolve_vault(args.vault),
            description=args.description,
            parser=parser,
            repository=args.repository,
        )
    elif args.cmd in {"doctor", "search", "remember"}:  # pragma: no branch  # exhaustive parser
        ttl = search_ttl_seconds()
        with search_ttl(ttl, label=args.cmd), command_deadline(ttl):
            return run_retrieval_command(args)

    return 0


def run_reindex(args: argparse.Namespace) -> int:
    if queue_running_worker(args):
        return 0
    # Bound the ENTIRE reindex, not just full_reindex(): setup steps
    # (vault resolution, config load, Indexer init / fingerprint check) also
    # do filesystem reads that can block indefinitely on a contended/stalled
    # path. A hang there escaped the old full_reindex-only guard and left an
    # orphaned process (observed via a worker stuck in a bare open() during
    # Indexer init). The watchdog inside search_ttl force-exits regardless.
    try:
        with search_ttl(args.timeout_seconds, label="reindex"):
            from lib.vault_index.config import load_config
            from lib.vault_index.index_worker import foreground_reindex
            from lib.vault_index.indexer import Indexer

            vault = resolve_vault(args.vault)
            cache = active_cache(default_cache_dir_for_vault(vault))
            if args.paths and (cache is None or not (cache / "index.sqlite").exists()):
                # Building a new index is a full sync's job, not a file update's.
                print("reindex: deferred (index not built yet)", file=sys.stderr)
                return 3
            if args.paths:
                assert cache is not None
                idx = Indexer(vault_root=vault, cache_dir=cache, config=load_config())
                return index_selected_paths(idx, args.paths)
            if sys.stderr.isatty():
                # NOTE: docs/CLI.md explains discovery and the foreground counter.
                print("Reindexing: discovering files and preparing the index…", file=sys.stderr, flush=True)
                progress = ReindexProgress()
                try:
                    stats = foreground_reindex(
                        vault, force=args.force, progress=progress, embedding_progress=progress.embedding
                    )
                finally:
                    progress.close()
            else:
                stats = foreground_reindex(vault, force=args.force)
    except IndexBusyError:
        print(
            "reindex: another index operation is in progress (lock held); exiting cleanly.",
            file=sys.stderr,
        )
        return 0
    except SearchTimeoutError as exc:
        print(f"reindex: timed out ({exc})", file=sys.stderr)
        return 124
    print(
        f"Indexed: {stats.indexed}, Skipped: {stats.skipped}, Deleted: {stats.deleted}",
        flush=True,
    )
    return 0


def queue_running_worker(args: argparse.Namespace) -> bool:
    from lib.vault_index.index_worker import queue_index_update, worker_running

    vault = resolve_vault(args.vault)
    if not worker_running(vault):
        return False
    queue_index_update(vault, force=args.force, paths=None if args.force else args.paths)
    print("Queued index update")
    return True


def index_selected_paths(idx: Any, paths: list[str]) -> int:
    """Index named files now, or exit 3 when indexing must wait for a full sync."""
    try:
        stats = idx.index_paths(paths)
    except IndexBusyError as exc:
        print(f"reindex: deferred ({exc})", file=sys.stderr)
        return 3
    print(f"Indexed: {stats.indexed}, Skipped: {stats.skipped}, Deleted: {stats.deleted}", flush=True)
    return 0


def _exit_hard(code: int) -> None:
    """Flush stdio then `os._exit` to skip Python's atexit/asyncio shutdown.

    memweave/litellm/aiohttp leave non-daemon threads or pending tasks alive
    after `idx.full_reindex()` and `idx.search()` finish, which makes the
    interpreter hang on shutdown — confirmed on both dream-machine (Linux
    Python 3.13) and mac mini (Apple Silicon Python 3.13), where the hourly
    cron piled up zombie `reindex` processes overnight. Force-exit is the
    workaround required for the asyncio daemon-thread mismatch.

    Called from `cli_main()` (the console-script entry point) so it applies
    whether the CLI is invoked via `python -m lib.vault_index.cli` or via
    the `obsidian-knowledge` entry point.
    """
    # A vanished reader makes flushing raise BrokenPipeError. Escaping here
    # would fall into normal interpreter shutdown, which waits forever on the
    # same dependency threads, after the command deadline was already disarmed.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(OSError, ValueError):
            stream.flush()
    os._exit(code)


def cli_main() -> None:
    """Console-script entry point. See [project.scripts] in pyproject.toml."""
    code = 1
    try:
        code = main()
    except SystemExit as exc:  # argparse and parser.error must still exit hard
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except KeyboardInterrupt:
        code = 130
    except SearchTimeoutError as exc:
        print(f"obsidian-knowledge: timed out ({exc})", file=sys.stderr)
        code = 124
    except (OSError, ValueError, yaml.YAMLError, subprocess.SubprocessError, IndexBusyError) as exc:
        print(f"obsidian-knowledge: {exc}", file=sys.stderr)
        code = 2
    except Exception:  # allow: exception-handling  (CLI must bypass dependency shutdown hangs)
        with contextlib.suppress(OSError):
            traceback.print_exc()
        code = 1
    finally:
        # NOTE: docs/hooks.md defines optional-hook failure policy. Guards use a separate CLI.
        _exit_hard(0 if sys.argv[1:2] == ["_hook"] else code)


if __name__ == "__main__":
    cli_main()
