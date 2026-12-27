import json
import functools
import importlib.util
import stat
import re
from pathlib import Path
import hashlib
import math
import secrets
import shlex
import threading
from collections import Counter, OrderedDict
from contextlib import contextmanager
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from urllib.parse import urlparse


def _env_path(name: str, default: str = "") -> str:
    value = os.environ.get(name, default).strip()
    return os.path.expanduser(value) if value else ""


def _listener_mail_db() -> str:
    """Return the SQLite file opened by the configured live mail listener.

    Both the native and legacy databases can remain on disk after a migration,
    so file existence does not identify the active writer.  The installer
    normally supplies ``AGENTSTACK_MAIL_DB``; this read-only listener probe is
    for direct dashboard runs where that generated environment is absent.
    """
    endpoint = os.environ.get(
        "AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"
    ).strip()
    try:
        port = urlparse(endpoint).port
    except ValueError:
        return ""
    if port is None:
        return ""
    lsof = shutil.which("lsof")
    if not lsof and os.path.isfile("/usr/sbin/lsof"):
        lsof = "/usr/sbin/lsof"
    if not lsof:
        return ""
    try:
        listeners = subprocess.run(
            [lsof, "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if listeners.returncode != 0:
        return ""
    databases: set[str] = set()
    for pid in listeners.stdout.split():
        if not pid.isdigit():
            continue
        try:
            opened = subprocess.run(
                [lsof, "-a", "-p", pid, "-Fn"],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if opened.returncode != 0:
            continue
        for line in opened.stdout.splitlines():
            path = line[1:] if line.startswith("n") else ""
            if path.endswith(".sqlite3") and os.path.isfile(path):
                databases.add(os.path.realpath(path))
    return next(iter(databases)) if len(databases) == 1 else ""


def _default_mail_db() -> str:
    """Resolve the active listener before considering on-disk defaults.

    The installer passes AGENTSTACK_MAIL_DB, so this default only applies when
    the dashboard is run directly.  Prefer the database actually opened by the
    configured listener; only fall back to this stack's database when no live
    writer can be identified.
    """
    live = _listener_mail_db()
    if live:
        return live
    home = os.path.expanduser("~")
    return os.path.join(home, ".agentstack", "mail", "storage.sqlite3")


DB_PATH = _env_path("AGENTSTACK_MAIL_DB") or _default_mail_db()
RUNTIME_DIR = _env_path("AGENTSTACK_RUNTIME_DIR", "~/.agentstack/runtime")
# ORRERY Mail project human_key。未設定なら PROJECT_ID fallback で degrade する。
PROJECT_HUMAN_KEY = (
    os.environ.get("AGENTSTACK_PROJECT_KEY", "").strip()
    or _env_path("AGENTSTACK_VAULT", "")
)
PROJECT_ID = 1  # フォールバック既定（projects に human_key 不一致のとき）

# 「活発度」の集計窓（秒）。DB 内の最新メッセージ時刻を基準にする。
ACT_WINDOW_SEC = 6 * 3600


_LIVE_PARENT_CACHE: dict[str, object] = {"ts": 0.0, "value": None, "generations": None}
_PARENT_CACHE_LOCK = threading.Lock()
_PARENT_CACHE_EPOCH = 0
_LIVE_PARENT_TTL = 10.0
# PARENT_AGENT is read once per session generation (name, id, creation time, server pid)
# rather than on every refresh, and asked again after this long, whether it was
# found or not: a variable set just after the session appeared, or set again
# later, is picked up. Any POST drops the memo too (forget_parents).
_PARENT_MISS_TTL = 60.0
_PARENT_BY_SESSION: dict[str, tuple[tuple[str, ...], str, str, float]] = {}
_PARENT_ENV_KEYS = ("PARENT_AGENT", "AGENTSTACK_PROJECT_KEY")


def forget_parents() -> None:
    global _PARENT_CACHE_EPOCH
    with _PARENT_CACHE_LOCK:
        _PARENT_CACHE_EPOCH += 1
        _PARENT_BY_SESSION.clear()
        _LIVE_PARENT_CACHE.update(ts=0.0, value=None, generations=None)


def _parent_env_value(line: str, key: str) -> str | None:
    if line == f"-{key}":
        return ""
    if line.startswith(f"{key}="):
        return line.split("=", 1)[1]
    return None


def _read_parent_env(tmux: str, env: dict[str, str], target: str) -> tuple[str, str] | None:
    parent_key, scope_key = _PARENT_ENV_KEYS
    try:
        shown = subprocess.run(
            [tmux, "show-environment", "-t", target, parent_key, ";",
             "show-environment", "-t", target, scope_key],
            capture_output=True, text=True, timeout=5, env=env,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    lines = shown.stdout.splitlines()
    if shown.returncode == 0 and len(lines) == 2:
        parent = _parent_env_value(lines[0], parent_key)
        scope = _parent_env_value(lines[1], scope_key)
        if parent is not None and scope is not None:
            return parent.strip(), scope
    if shown.returncode == 1:
        diagnostic = shown.stderr.strip()
        if not lines and diagnostic == f"unknown variable: {parent_key}":
            return "", ""
        if (len(lines) == 1 and _parent_env_value(lines[0], parent_key) is not None
                and diagnostic == f"unknown variable: {scope_key}"):
            return "", ""
    return None


def _read_parent_env_batch(
    tmux: str, env: dict[str, str], targets: list[str],
) -> dict[str, tuple[str, str]]:
    if len(targets) < 2:
        return {}
    marker = f"orrery-parent-{secrets.token_hex(16)}"
    requests = [(target, key) for target in targets for key in _PARENT_ENV_KEYS]
    args = [tmux]
    for target, key in requests:
        if len(args) > 1:
            args.append(";")
        # Run each lookup in a subcommand so an unset variable or lost target
        # cannot abort the rest of the queue. Read only the named session keys.
        command = shlex.join(("show-environment", "-t", target, key))
        args.extend(("if-shell", "-F", "1", command, ";", "display-message", "-p", marker))
    try:
        shown = subprocess.run(args, capture_output=True, text=True, timeout=5, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return {}
    parts = re.split(rf"(?m)^{marker}\n", shown.stdout)
    diagnostics = shown.stderr.splitlines()
    if (len(parts) != len(requests) + 1 or parts[-1] or shown.returncode not in (0, 1)
            or (shown.returncode and not diagnostics)):
        return {}

    errors = iter(diagnostics)
    values = {target: [] for target in targets}
    for (target, key), part in zip(requests, parts[:-1]):
        lines = part.splitlines()
        if part:
            value = _parent_env_value(lines[0], key) if len(lines) == 1 else None
        else:
            diagnostic = next(errors, None)
            if diagnostic == f"unknown variable: {key}":
                value = ""
            elif diagnostic in (f"no such session: {target}", f"can't find session: {target}"):
                value = None
            else:
                return {}
        values[target].append(value)
    if next(errors, None) is not None:
        return {}
    return {target: (parent.strip(), scope) for target, (parent, scope) in values.items()
            if parent is not None and scope is not None}


def _live_parents(project_key: str) -> dict[str, str]:
    """Child -> parent from live tmux sessions bound to the resolved project.

    The message-derived lineage below infers a parent from the child's oldest
    high-importance inbound message, which was the delegation mail. Spawning
    with the task embedded in the prompt removes that mail, and with it the
    only record that the child had a parent at all -- so a child stayed
    unattached until it happened to report back. The spawner exports
    PARENT_AGENT into the child's tmux session, which states the relationship
    directly and is available the moment the session exists.

    One tmux client can read uncached generations together. Every lookup
    still lists session generations so a replaced server or session cannot
    inherit a cached edge. Environment changes within a single generation
    are picked up on per-session memo expiry or invalidation.
    """
    now = time.monotonic()
    with _PARENT_CACHE_LOCK:
        epoch = _PARENT_CACHE_EPOCH
    tmux = shutil.which("tmux")
    if not tmux:
        return {}
    listing_args = [tmux, "list-sessions", "-F",
                    "#{session_name}\t#{session_id}\t#{session_created}\t#{pid}"]
    env = {**os.environ, "LC_ALL": "C.UTF-8"}
    try:
        listing = subprocess.run(
            listing_args, capture_output=True, text=True, timeout=5,
            # A C-locale client gets the TABs back as "_".
            env=env,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return {}
    if listing.returncode != 0:
        # No server, or one that was briefly unreachable -- the exit code does
        # not say which. Only successful listings are cached, so a momentary
        # failure cannot pin an empty lineage for the whole TTL. Retrying costs
        # one `list-sessions`; the expensive part is the per-session lookup
        # below, which this path never reaches.
        return {}
    # The cheap listing is required even during the aggregate cache TTL.
    # Never reuse a cached result for an incomplete (old/demo) listing.
    rows = [line.rsplit("\t", 3) for line in listing.stdout.splitlines() if line.strip()]
    def valid_generation(fields):
        return (len(fields) == 4 and fields[0].strip()
                and re.fullmatch(r"\$[0-9]+", fields[1])
                and re.fullmatch(r"[0-9]+", fields[2])
                and re.fullmatch(r"[0-9]+", fields[3])
                and any(d != "0" for d in fields[3]))

    generations = {fields[0].strip(): tuple(fields[1:]) for fields in rows
                   if valid_generation(fields)}
    complete = len(generations) == len(rows)
    with _PARENT_CACHE_LOCK:
        if epoch != _PARENT_CACHE_EPOCH:
            return {}
        cache = _LIVE_PARENT_CACHE
        cached = cache["value"]
        if (complete and cached is not None and cache.get("generations") == generations
                and now - float(cache["ts"]) < _LIVE_PARENT_TTL):
            return {child: parent for child, (parent, scope) in cached.items()
                    if scope == project_key} if project_key else {}
        memo = _PARENT_BY_SESSION.copy()
    # Accumulate observations locally. A POST can invalidate while tmux is
    # running; never publish any pre-invalidation observations afterwards.
    pending_memo = {}
    invalid_generations = set()
    parents: dict[str, tuple[str, str]] = {}
    seen: set[str] = set()
    observed_generations: dict[str, tuple[str, ...]] = {}
    reads = []
    queried_generation = False
    read_failed = False
    for fields in rows:
        # name, id, creation time, server pid. The pid tells apart a session of
        # a restarted tmux server that got the same id in the same second.
        session = fields[0].strip()
        generation = tuple(fields[1:]) if valid_generation(fields) else None
        if not session:
            continue
        seen.add(session)
        # Partial rows cannot be cached, but retain the available fields for
        # the post-read check when targeting a session ID.
        row_identity = tuple(fields[1:]) if len(fields) == 4 else None
        if row_identity is not None:
            observed_generations[session] = row_identity
        if generation is None:
            invalid_generations.add(session)
        known = memo.get(session)
        if (generation is not None and known is not None and known[0] == generation
                and now - known[3] < _PARENT_MISS_TTL):
            if known[1] and known[2]:
                parents[session] = (known[1], known[2])
            continue
        # Read only the two named values in one tmux command queue, using the
        # session ID where available rather than a potentially reused name.
        target = (fields[1] if len(fields) == 4 and re.fullmatch(r"\$[0-9]+", fields[1])
                  else "=" + session)
        queried_generation |= row_identity is not None
        reads.append((session, generation, target))

    target_counts = Counter(fields[1] for fields in rows if len(fields) == 4)
    name_counts = Counter(fields[0].strip() for fields in rows)
    targets = [target for session, generation, target in reads
               if generation is not None and target_counts[target] == name_counts[session] == 1]
    batch = _read_parent_env_batch(tmux, env, targets)
    for session, generation, target in reads:
        values = batch.get(target)
        if values is None:
            values = _read_parent_env(tmux, env, target)
        if values is None:
            # An unavailable or undecodable read is not a negative observation.
            # Retry next poll instead of caching a missing edge.
            read_failed = True
            invalid_generations.add(session)
            continue
        parent, scope = values
        if parent and scope:
            parents[session] = (parent, scope)
        if generation is not None:
            pending_memo[session] = (generation, parent, scope, now)
    # A new tmux server can reuse a session ID between list-sessions and the
    # environment lookup. Recheck the whole generation before adopting a new
    # observation; never associate the replacement server's metadata with the
    # old name. A failed recheck is not evidence of an empty server.
    stable = not read_failed
    if queried_generation:
        current: dict[str, tuple[str, ...]] = {}
        try:
            verified = subprocess.run(listing_args, capture_output=True, text=True, timeout=5, env=env)
            if verified.returncode == 0:
                for line in verified.stdout.splitlines():
                    fields = line.rsplit("\t", 3)
                    if len(fields) == 4:
                        current[fields[0].strip()] = tuple(fields[1:])
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            pass
        for session, generation in observed_generations.items():
            if current.get(session) != generation:
                parents.pop(session, None)
                invalid_generations.add(session)
                stable = False
    with _PARENT_CACHE_LOCK:
        if epoch != _PARENT_CACHE_EPOCH:
            return {}
        _PARENT_BY_SESSION.update(pending_memo)
        for gone in (set(_PARENT_BY_SESSION) - seen) | invalid_generations:
            _PARENT_BY_SESSION.pop(gone, None)
        if stable and complete:
            _LIVE_PARENT_CACHE.update(ts=now, value=dict(parents), generations=generations)
        else:
            _LIVE_PARENT_CACHE.update(ts=0.0, value=None, generations=None)
    return {child: parent for child, (parent, scope) in parents.items()
            if scope == project_key} if project_key else {}


# Child filenames follow child_resume.SAFE_NAME; parent names follow the proxy rule.
_LINEAGE_CHILD_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_LINEAGE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,127}")
_LINEAGE_PROVIDERS = {
    "claude": "claude", "claude-code": "claude",
    "codex": "codex", "codex-cli": "codex", "dsh": "dsh", "hermes": "hermes",
}


def _lineage_private_json(path: Path) -> dict:
    """Read bounded, owner-private JSON without following the file's symlink."""
    try:
        if path.is_symlink():
            return {}
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 65536):
                return {}
            raw = source.read(65537)
        if len(raw) > 65536:
            return {}
        state = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def _lineage_state(directory: Path, name: str) -> dict:
    if directory.is_symlink() or any(
        (directory / filename).exists() or (directory / filename).is_symlink()
        for filename in (f".{name}.registration-pending.json", f".{name}.legacy-migration.json")
    ):
        return {}
    return _lineage_private_json(directory / f"{name}.json")


@functools.lru_cache(maxsize=1)
def _lineage_native_connections():
    path = Path(__file__).resolve().parents[1] / "hooks" / "native_connections.py"
    spec = importlib.util.spec_from_file_location("agentstack_graph_native_connections", path)
    if spec is None or spec.loader is None:
        raise ValueError("Native connection validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ValueError("Native connection validator is unavailable") from exc
    return module


def _native_recorded_standalone(directory: Path, state: dict) -> bool:
    """Verify selected launch identity without requiring a resumable session."""
    if state.get("harness") != state.get("program"):
        return False
    raw_directory = state.get("harness_state_dir")
    if not isinstance(raw_directory, str):
        return False
    try:
        runtime = directory.parent.resolve()
        owned = runtime / "child-agents" / (state["agent_name"] + ".harness")
        selected = Path(raw_directory)
        if (not selected.is_absolute() or selected.is_symlink() or owned.is_symlink()
                or not selected.is_dir() or not owned.is_dir()
                or (selected != owned and selected.parent != owned)):
            return False
        kind_args = {"kind": state["harness_backend_kind"]} if "harness_backend_kind" in state else {}
        kind = _lineage_native_connections().connection_kind(state.get("harness_backend"), **kind_args)
        launch = _lineage_private_json(selected / "input.json")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError):
        return False
    return (launch.get("agent_name") == state["agent_name"]
            and launch.get("program") == state["program"]
            and launch.get("project_key") == state["project_key"]
            and launch.get("backend_id") == state["harness_backend"]
            and launch.get("backend_kind", kind) == kind
            and launch.get("runtime_dir") == str(runtime)
            and launch.get("state_dir") == str(selected)
            and "parent_agent" in launch and launch["parent_agent"] is None)


def _recorded_parents(registrations: list[dict], project_key: str) -> dict[str, str]:
    """Recover explicit launch lineage after resume loses its tmux environment."""
    directory = Path(_env_path("AGENTSTACK_RUNTIME_DIR") or RUNTIME_DIR) / "child-agents"
    parents = {}
    # Most historical registrations have no retained launch file. One
    # directory listing can eliminate thousands of failed per-name probes.
    # This is only a candidate filter: owner, pending-state, symlink and
    # exact registration identity checks remain unchanged. Failed listing
    # falls back to direct lookup, including searchable but non-listable
    # directories. Case-fold only filenames, for case-insensitive volumes.
    candidates = None
    if len(registrations) >= 24 and not directory.is_symlink():
        try:
            with os.scandir(directory) as entries:
                candidates = {entry.name.casefold() for entry in entries
                              if entry.name.casefold().endswith(".json")}
        except OSError:
            pass
    for registration in registrations:
        name = registration["name"]
        provider = _LINEAGE_PROVIDERS.get(registration["program"])
        if not isinstance(name, str) or not _LINEAGE_CHILD_NAME.fullmatch(name) or not provider:
            continue
        if candidates is not None and (name + ".json").casefold() not in candidates:
            continue
        state = _lineage_state(directory, name)
        if (type(state.get("schema_version")) is not int or state["schema_version"] != 1
                or type(state.get("agent_id")) is not int
                or state["agent_id"] <= 0 or state["agent_id"] != registration["id"]
                or state.get("agent_name") != name or state.get("project_key") != project_key
                or state.get("provider") != provider
                or not isinstance(state.get("program"), str)
                or _LINEAGE_PROVIDERS.get(state["program"]) != provider
                or state.get("launch_origin") not in ("child", "standalone")
                or state.get("tools_change_generation")):
            continue
        if (state.get("launch_origin") == "standalone"
                or provider == "codex" and state.get("codex_standalone") is True):
            parents[name] = ""
            continue
        if state.get("launch_origin") != "child":
            continue
        parent = state.get("parent_agent")
        if isinstance(parent, str) and parent != name and _LINEAGE_NAME.fullmatch(parent):
            parents[name] = parent
        elif parent is None and provider in ("dsh", "hermes") and _native_recorded_standalone(directory, state):
            parents[name] = ""
    return parents


class _TimestampDiagnostics:
    def __init__(self) -> None:
        self.fields: dict[str, int] = {}

    def invalid(self, field: str, count: int = 1) -> None:
        if count > 0:
            self.fields[field] = self.fields.get(field, 0) + count

    def payload(self) -> dict:
        return {
            "invalid_count": sum(self.fields.values()),
            "fields": dict(sorted(self.fields.items())),
        }


def _to_epoch(
    value: object,
    *,
    field: str = "timestamp",
    diagnostics: _TimestampDiagnostics | None = None,
) -> int | None:
    """Normalize ORRERY Mail timestamps to whole UTC epoch seconds.

    Rust ORRERY Mail stores numeric timestamps as Unix microseconds.  Legacy
    Python builds store ISO text.  Invalid non-empty values stay distinct from
    the real Unix epoch: callers receive ``None`` and diagnostics record the
    field instead of silently turning corruption into a plausible zero.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        if isinstance(value, bool):
            raise ValueError("boolean is not a timestamp")
        if isinstance(value, int):
            return value // 1_000_000
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("non-finite timestamp")
            return int(value / 1_000_000)
        if not isinstance(value, str):
            raise TypeError(f"unsupported timestamp type: {type(value).__name__}")
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (OSError, OverflowError, TypeError, ValueError):
        if diagnostics is not None:
            diagnostics.invalid(field)
        return None


try:
    from . import graph_aggregate
except ImportError:
    import graph_aggregate


def _sql_epoch(column: str) -> str:
    """SQLite expression matching :func:`_to_epoch` for DB-owned values."""
    return graph_aggregate.epoch(column)


def _sql_invalid(column: str) -> str:
    return graph_aggregate.invalid(column)


def _has_column(con: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in con.execute(f"PRAGMA table_info({table})"))


def _local_agent_filter(con: sqlite3.Connection, alias: str = "") -> str:
    """SQL predicate excluding peer-mail shadow rows from local graph/mail reads."""
    prefix = f"{alias}." if alias else ""
    clause = f"instr({prefix}name, '@') = 0"
    if _has_column(con, "agents", "program"):
        clause += f" AND COALESCE({prefix}program, '') != 'peer-mail'"
    return clause


def _mobile_party_filter(con: sqlite3.Connection, alias: str, allowed) -> tuple[str, list]:
    """Local-party predicate; an explicitly paired peer name is let through."""
    prefix = f"{alias}."
    clause = _local_agent_filter(con, alias)
    values = list(allowed)
    if values:
        clause = (f"({clause} OR lower({prefix}name) IN "
                  f"({','.join('lower(?)' for _ in values)}))")
    return clause, values


def _mobile_match(column: str, value: str) -> str:
    """Shadow names match case-insensitively; local names keep exact matching."""
    return f"lower({column})=lower(?)" if "@" in value else f"{column}=?"


def _resolve_project_id(con) -> int:
    """明示keyを解決し、未指定の場合だけ既定projectを使う。"""
    verified_id = getattr(con, "mail_project_id", None)
    if verified_id is not None:
        return verified_id
    if not PROJECT_HUMAN_KEY:
        return PROJECT_ID
    row = con.execute(
        "SELECT id FROM projects WHERE human_key = ?",
        (PROJECT_HUMAN_KEY,),
    ).fetchone()
    if row and row[0] is not None:
        return int(row[0])
    raise LookupError("Mail project not found")


def mobile_mail_metadata(
    con: sqlite3.Connection, project_id: int, window: str,
    *, now: float | None = None, event_limit: int = 200, cursors=None,
) -> dict:
    """Read delivery metadata only; never select message content or change ACK.

    Counts are recipient rows by direction/kind in the requested event-time
    window. The bounded timeline is separate from those complete aggregates.
    Same-second rows sort by message id then recipient id, both descending.
    """
    try:
        from dashboard.mobile_projection import WINDOWS as windows
    except ModuleNotFoundError:
        from mobile_projection import WINDOWS as windows
    if window not in windows or not 1 <= event_limit <= 200:
        raise ValueError('invalid mobile Mail window or limit')
    checked = int(time.time() if now is None else now)
    lower = checked - windows[window] if windows[window] is not None else None
    epoch = _sql_epoch('m.created_ts')
    local_filter = f"{_local_agent_filter(con, 'sa')} AND {_local_agent_filter(con, 'ra')}"
    cte = f'''WITH delivery AS (
        SELECT m.id AS message_id, mr.agent_id AS recipient_id,
               sa.name AS source, ra.name AS target, mr.kind AS kind,
               {epoch} AS event_at
        FROM messages m
        CROSS JOIN message_recipients mr ON mr.message_id=m.id
        CROSS JOIN agents sa ON sa.id=m.sender_id AND sa.project_id=m.project_id
        CROSS JOIN agents ra ON ra.id=mr.agent_id AND ra.project_id=m.project_id
        WHERE m.project_id=? AND mr.kind IN ('to','cc') AND {local_filter}
    ) '''
    bounds = 'event_at IS NOT NULL AND event_at<=?'
    args = [project_id, checked]
    if lower is not None:
        bounds += ' AND event_at>=?'
        args.append(lower)
    # An extra row detects truncation without presenting a partial aggregate
    # as a complete graph. This limit also bounds the metadata HTTP response.
    edge_rows = con.execute(cte + f'''
        SELECT source,target,kind,COUNT(*) AS count,MAX(event_at) AS last_ts
        FROM delivery WHERE {bounds} GROUP BY source,target,kind
        ORDER BY count DESC,source,target,kind LIMIT 10001
    ''', args).fetchall()
    timeline = con.execute(cte + f'''
        SELECT message_id,recipient_id,source,target,kind,event_at
        FROM delivery WHERE {bounds}
        ORDER BY event_at DESC,message_id DESC,recipient_id DESC LIMIT ?
    ''', [*args, event_limit + 1]).fetchall()
    invalid = int(con.execute(cte + 'SELECT COUNT(*) FROM delivery WHERE event_at IS NULL',
                              [project_id]).fetchone()[0])
    edges = [dict(zip(('source','target','kind','count','last_ts'), row)) for row in edge_rows[:10000]]
    events = []
    for message_id, recipient_id, source, target, kind, event_at in timeline[:event_limit]:
        # Stable per-recipient-row key: does not expose Mail's internal ids.
        key = hashlib.sha256(f'{project_id}:{message_id}:{recipient_id}'.encode()).hexdigest()[:32]
        events.append({'key': key, 'source': source, 'target': target,
                       'kind': kind, 'event_at': event_at, 'count': 1})
    registry = MOBILE_MAIL_CURSORS if cursors is None else cursors
    scope = _mobile_scope(con, project_id)
    next_cursor = registry.issue(scope, window, tuple(timeline[event_limit-1][:2])+ (timeline[event_limit-1][5],),
                                 event_limit) if len(timeline)>event_limit else None
    return {'status': 'available', 'window': window, 'events': events, 'scope':scope,
            'next_cursor':next_cursor,
            'edges': edges, 'events_truncated': len(timeline) > event_limit,
            'edges_truncated': len(edge_rows) > 10000,
            'invalid_timestamps': invalid, 'degraded': bool(invalid or len(edge_rows) > 10000),
            'observed_at': checked}


class MobileMailCursors:
    """Opaque bounded process-local metadata positions, never body handles."""
    def __init__(self, *, clock=time.monotonic, limit=256, ttl=600):
        self.clock, self.limit, self.ttl = clock, limit, ttl
        self._items, self._lock = OrderedDict(), threading.Lock()

    def issue(self, scope, window, boundary, size=200, *, pair=None, direction='both', kind='mail', seen=0):
        with self._lock:
            self._expire()
            key=secrets.token_hex(16)
            self._items[key]=(self.clock()+self.ttl,scope,window,boundary,size,pair,direction,kind,seen)
            while len(self._items)>self.limit:self._items.popitem(last=False)
            return key

    def _expire(self):
        for key,value in list(self._items.items()):
            if value[0]<=self.clock():self._items.pop(key,None)

    def resolve(self,key,scope,window,*,pair=None,direction='both',kind='mail'):
        with self._lock:
            self._expire()
            value=self._items.get(key)
            if value is None or (value[1],value[2],value[5],value[6],value[7])!=(scope,window,pair,direction,kind):
                raise LookupError('mobile_cursor_expired')
            if kind=='cache':self._items.pop(key,None)
            return value[3],value[4],value[8]


MOBILE_MAIL_CURSORS=MobileMailCursors()
_MOBILE_NONCE=secrets.token_hex(16)


@contextmanager
def mobile_mail_read(con):
    """A read transaction and a two-second SQLite work budget, no Mail writes."""
    deadline=time.monotonic()+2
    own=not con.in_transaction
    if own:con.execute('BEGIN')
    con.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
    try:yield
    finally:
        con.set_progress_handler(None,0)
        if own:con.rollback()


def _mobile_scope(con,pid):
    db=next((row[2] for row in con.execute('PRAGMA database_list') if row[1]=='main'),'')
    if db:
        st=os.stat(db);identity=(os.path.realpath(db),st.st_dev,st.st_ino)
    else:identity=('memory',id(con))
    return hashlib.sha256(repr((_MOBILE_NONCE,pid,identity)).encode()).hexdigest()[:32]


def _mobile_delivery(con,pid,window,now,pair=None,direction='both',shadow=None,include_shadow=False):
    try:from dashboard.mobile_projection import WINDOWS, endpoint
    except ModuleNotFoundError:from mobile_projection import WINDOWS, endpoint
    if window not in WINDOWS:raise ValueError('invalid_window')
    if direction not in {'both','forward','reverse'}:raise ValueError('invalid_direction')
    allowed=[n for n in (pair or ()) if '@' in n]
    if shadow is not None:allowed.append(endpoint(shadow,shadow=True))
    if include_shadow:
        # The activity list asks for the other machine's rows as well; this is
        # not an ordinary local read and never feeds the graph aggregates.
        local_filter='1=1';filter_args=[]
    else:
        sa,sargs=_mobile_party_filter(con,'sa',allowed);ra,rargs=_mobile_party_filter(con,'ra',allowed)
        local_filter=f'{sa} AND {ra}';filter_args=[*sargs,*rargs]
    args=[pid,*filter_args,int(now)]
    bounds='event_at IS NOT NULL AND event_at<=?'
    if WINDOWS[window] is not None:
        bounds+=' AND event_at>=?';args.append(int(now)-WINDOWS[window])
    if pair is not None:
        if len(pair)!=2:raise ValueError('invalid_pair')
        a,b=(endpoint(n,shadow=True) for n in pair)
        if a==b and direction!='both':raise ValueError('invalid_direction')
        if direction=='both':bounds+=f' AND (({_mobile_match("source",a)} AND {_mobile_match("target",b)}) OR ({_mobile_match("source",b)} AND {_mobile_match("target",a)}))';args.extend((a,b,b,a))
        else:
            s,t=(a,b) if direction=='forward' else (b,a)
            bounds+=f' AND {_mobile_match("source",s)} AND {_mobile_match("target",t)}';args.extend((s,t))
    elif direction!='both':raise ValueError('invalid_pair')
    cte=f'''WITH delivery AS (
        SELECT m.id AS message_id,mr.agent_id AS recipient_id,sa.name AS source,ra.name AS target,
               mr.kind AS kind,{_sql_epoch('m.created_ts')} AS event_at
        FROM messages m JOIN message_recipients mr ON mr.message_id=m.id
        JOIN agents sa ON sa.id=m.sender_id AND sa.project_id=m.project_id
        JOIN agents ra ON ra.id=mr.agent_id AND ra.project_id=m.project_id
        WHERE m.project_id=? AND mr.kind IN ('to','cc') AND {local_filter}) '''
    return cte,bounds,args


def _mobile_event(pid,row):
    mid,rid,source,target,kind,stamp=row
    return {'key':hashlib.sha256(f'{pid}:{mid}:{rid}'.encode()).hexdigest()[:32],
            'source':source,'target':target,'kind':kind,'event_at':stamp,'count':1}


def mobile_mail_page(con,pid,window,cursor=None,*,now=None,cursors=None,pair=None,direction='both',include_shadow=False):
    now=time.time() if now is None else now
    registry=MOBILE_MAIL_CURSORS if cursors is None else cursors
    scope=_mobile_scope(con,pid)
    cte,bounds,args=_mobile_delivery(con,pid,window,now,pair,direction,include_shadow=include_shadow)
    size=200
    if cursor is not None:
        (mid,rid,stamp),size,_=registry.resolve(cursor,scope,window,pair=pair,direction=direction)
        bounds+=' AND (event_at,message_id,recipient_id)<(?,?,?)';args.extend((stamp,mid,rid))
    with mobile_mail_read(con):
        rows=con.execute(cte+f'''SELECT message_id,recipient_id,source,target,kind,event_at
            FROM delivery WHERE {bounds} ORDER BY event_at DESC,message_id DESC,recipient_id DESC LIMIT ?''',
            [*args,size+1]).fetchall()
    more=len(rows)>size
    last=rows[size-1] if more else None
    token=registry.issue(scope,window,(last[0],last[1],last[5]),size,pair=pair,direction=direction) if more else None
    return {'status':'available','scope':scope,'window':window,'events':[_mobile_event(pid,r) for r in rows[:size]],
            'next_cursor':token,'observed_at':int(now),'pair':list(pair) if pair else None,'direction':direction}


def _mobile_content(con,pid,mid):
    # Read bounded values only AFTER canonical project/delivery/period admission.
    row=con.execute('''SELECT typeof(subject),substr(subject,1,513),typeof(body_md),
        substr(CAST(body_md AS BLOB),1,65537),length(CAST(body_md AS BLOB))
        FROM messages WHERE id=? AND project_id=?''',(mid,pid)).fetchone()
    if row is None or row[0]!='text' or row[2]!='text':raise LookupError('mobile_content_unavailable')
    subject,raw=row[1],row[3]
    cut=raw[:65536]
    try:body=cut.decode('utf-8')
    except UnicodeDecodeError as exc:
        if len(raw)<=65536 or exc.end!=len(cut) or exc.reason!='unexpected end of data':raise ValueError('mobile_content_encoding') from None
        body=cut[:exc.start].decode('utf-8')
    value={'subject':subject[:512],'body':body,'subject_truncated':len(subject)>512,'body_truncated':row[4]>len(body.encode())}
    revision=hashlib.sha256(json.dumps([value,row[4]],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()[:32]
    return value,revision


def node_history_page(con, project_key, params, *, runtime, surface):
    try:
        from dashboard import external_mcp
    except ModuleNotFoundError:
        import external_mcp
    node_history = external_mcp.history_api()

    if not con.in_transaction:
        con.execute("BEGIN")
    project = con.execute("SELECT id FROM projects WHERE human_key=?", (project_key,)).fetchone() if project_key else None
    if project is None:
        raise node_history.ReadError(404, "mail_node_unavailable")
    pid = project[0]
    instance, bindings = external_mcp.project_bindings(con, Path(runtime), pid)
    target = params["mail_agent_id"]
    if (instance is None or external_mcp.instance_id(params["mail_instance_id"]) != external_mcp.instance_id(instance)
            or target not in bindings
            or con.execute("SELECT 1 FROM agents WHERE id=? AND project_id=?", (target, pid)).fetchone() is None):
        raise node_history.ReadError(404, "mail_node_unavailable")
    # The phone's existing delivery projection excludes remote shadow Mail
    # unless an explicit peer pair was selected, which this Reader does not do.
    party_filter = None
    if surface == "mobile":
        def party_filter(alias):
            return _local_agent_filter(con, alias)
    page = node_history.Page(target, instance, params["limit"], params["cursor"],
                             scope=("local-operator", surface, project_key), project=pid, party_filter=party_filter)
    return page.read(con)


def mobile_mail_detail(con,pid,window,key,*,mode='content',now=None,shadow=None):
    try:from dashboard.mobile_projection import EVENT_KEY
    except ModuleNotFoundError:from mobile_projection import EVENT_KEY
    if not isinstance(key,str) or not EVENT_KEY.fullmatch(key) or mode not in {'content','revision','subject'}:raise ValueError('invalid_event')
    now=time.time() if now is None else now
    cte,bounds,args=_mobile_delivery(con,pid,window,now,shadow=shadow)
    scope=_mobile_scope(con,pid)
    con.create_function('mobile_event_key',2,lambda mid,rid:hashlib.sha256(f'{pid}:{mid}:{rid}'.encode()).hexdigest()[:32],deterministic=True)
    with mobile_mail_read(con):
        found=con.execute(cte+f'''SELECT message_id,recipient_id,source,target,kind,event_at
            FROM delivery WHERE {bounds} AND mobile_event_key(message_id,recipient_id)=? LIMIT 2''',[*args,key]).fetchall()
        if len(found)!=1:raise LookupError('mobile_event_unavailable')
        event=_mobile_event(pid,found[0])
        if mode=='subject':
            subject,importance=con.execute('SELECT substr(subject,1,160),importance FROM messages WHERE id=?',
                                           (found[0][0],)).fetchone()
            return {'scope':scope,'event':event,'subject':subject,'importance':importance}
        value,revision=_mobile_content(con,pid,found[0][0])
    fingerprint=hashlib.sha256(f'{scope}:{found[0][0]}'.encode()).hexdigest()[:32]
    result={'scope':scope,'event':event,'fingerprint':fingerprint,'revision':revision}
    if mode=='content':result.update(value)
    return result


def mobile_mail_cache_page(con,pid,cursor=None,*,now=None,cursors=None,max_bytes=4*1024*1024,bulk=False):
    """Loopback-only bounded 24h distinct-message batch; never a relay route."""
    now=time.time() if now is None else now
    scope=_mobile_scope(con,pid);registry=MOBILE_MAIL_CURSORS if cursors is None else cursors
    cte,bounds,args=_mobile_delivery(con,pid,'day',now)
    seen=0
    if cursor:
        (mid,stamp),_,seen=registry.resolve(cursor,scope,'day',kind='cache')
        bounds+=' AND (event_at,message_id)<(?,?)';args.extend((stamp,mid))
    room=min(512 if bulk else 32,2000-seen)
    with mobile_mail_read(con):
        found=con.execute(cte+f'''SELECT message_id,MAX(recipient_id),source,target,kind,event_at
            FROM delivery WHERE {bounds} GROUP BY message_id
            ORDER BY event_at DESC,message_id DESC LIMIT ?''',[*args,room+1]).fetchall()
        items=[];last=None;reason=None
        # Each item contributes its compact JSON and one comma after the first.
        # Re-encoding the entire page for every message made larger batches quadratic.
        envelope={'scope':scope,'items':[],'next_cursor':'f'*32,'complete':False,'reason':'count_limit'}
        size=len(json.dumps(envelope,separators=(',',':')).encode())
        for row in found[:room]:
            # MAX(recipient_id) with SQLite's single MAX selects the same row's
            # other columns, retaining one canonical to/cc delivery per message.
            value,revision=_mobile_content(con,pid,row[0])
            item={'scope':scope,'event':_mobile_event(pid,row),'revision':revision,
                  'fingerprint':hashlib.sha256(f'{scope}:{row[0]}'.encode()).hexdigest()[:32],**value}
            size+=bool(items)+len(json.dumps(item,separators=(',',':'),allow_nan=False).encode())
            if size>max_bytes-512:
                if bulk and len(items)>=32:break
                reason='serialized_batch_limit';break
            items.append(item);last=(row[0],row[5])
    more=len(found)>len(items)
    seen+=len(items)
    if more and seen>=2000:reason='count_limit'
    next_cursor=registry.issue(scope,'day',last,kind='cache',seen=seen) if more and last and seen<2000 else None
    return {'scope':scope,'items':items,'next_cursor':next_cursor,
            'complete':not more,'reason':reason,'observed_at':int(now)}


def mail_mark(*, connection: sqlite3.Connection | None = None):
    """Mail に新しい message か宛先が入ったかの印。build_graph と同じ DB・同じ ro の
    経路で読む。読めない（無い・busy）ときは待たずに None。

    宛先の行も見るのは、message の行だけが先に見える瞬間に作った graph を、
    同じ印のまま残さないため。どちらも主キーの索引で引くので安い。"""
    owned = connection is None
    con = connection
    try:
        if owned:
            if not os.path.exists(DB_PATH):
                return None
            con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=0)
        return tuple(con.execute(
            "SELECT (SELECT MAX(id) FROM messages),"
            " (SELECT MAX(message_id) FROM message_recipients)").fetchone())
    except sqlite3.Error:
        return None
    finally:
        if owned and con is not None:
            con.close()


def build_graph(*, connection: sqlite3.Connection | None = None, lineage_only: bool = False,
                lineage: dict | None = None, compact: bool = False) -> dict:
    """Build Mail graph data, or complete lineage from the same verified snapshot.

    compact: topology polls consume only endpoint pairs, so skip the activity
    window and the per-pair counts, kinds and last-message times.
    """
    diagnostics = _TimestampDiagnostics()
    owned = connection is None
    con = connection
    if owned:
        if not os.path.exists(DB_PATH):
            return {
                "nodes": [], "edges": [], "spawn": [],
                "timestamp_diagnostics": diagnostics.payload(), "degraded": False,
            }
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    summary_snapshot = False
    try:
        # Summary, activity, endpoints and lineage share a SQLite snapshot.
        indexed = graph_aggregate.has_index(con)
        if indexed and not con.in_transaction:
            con.execute("BEGIN")
            summary_snapshot = True
        cur = con.cursor()
        # 設定された project human_key から project id を解決する。
        try:
            PROJECT_ID = _resolve_project_id(con)
        except (LookupError, sqlite3.Error) as exc:
            return {
                "nodes": [], "edges": [], "spawn": [],
                "error": (
                    "Mail project not found"
                    if isinstance(exc, LookupError)
                    else "Mail project lookup failed (SQLite error)"
                ),
                "timestamp_diagnostics": diagnostics.payload(),
                "degraded": True,
            }

        # activity: 直近 ACT_WINDOW_SEC のメッセージ参加数（送信+受信）。
        # INTEGER microseconds と legacy ISO TEXT を同じ epoch seconds にしてから
        # MAX/filter する。raw MAX は mixed DB で TEXT を必ず勝たせてしまう。
        act_map: dict[str, int] = {}
        # An opt-in transaction-maintained summary (experimental, off by
        # default) can answer the same questions; None means use the SQL below.
        summary = (graph_aggregate.read_projection(
                       con, PROJECT_ID, compact=compact or lineage_only, lineage_only=lineage_only,
                       agent_filter=lambda alias: _local_agent_filter(con, alias))
                   if indexed else None)
        if summary is not None:
            latest, invalid_count, _ = summary
            if lineage is None:
                diagnostics.invalid("messages.created_ts", invalid_count)
        else:
            if summary_snapshot:
                con.rollback()
                summary_snapshot = False
            created_epoch = _sql_epoch("created_ts")
            latest_select = "NULL" if lineage_only or compact else f"MAX({created_epoch})"
            diagnostics_select = (
                f", SUM({_sql_invalid('created_ts')}) AS invalid_cnt" if lineage is None else ""
            )
            cur.execute(
                f"""SELECT {latest_select} AS mx{diagnostics_select}
                    FROM messages WHERE project_id = ?""",
                (PROJECT_ID,),
            )
            mx_row = cur.fetchone()
            latest = mx_row["mx"]
            if lineage is None:
                diagnostics.invalid("messages.created_ts", int(mx_row["invalid_cnt"] or 0))
        if latest is not None:
            cutoff = latest - ACT_WINDOW_SEC
            message_epoch = _sql_epoch("m.created_ts")
            cur.execute(
                f"""
                WITH normalized_messages AS (
                    SELECT m.id, m.sender_id, {message_epoch} AS created_epoch
                    FROM messages m
                    WHERE m.project_id = ?
                )
                SELECT nm, SUM(c) AS c FROM (
                    SELECT sa.name AS nm, COUNT(*) AS c
                    FROM normalized_messages m
                    JOIN agents sa ON sa.id = m.sender_id
                    WHERE m.created_epoch >= ?
                    GROUP BY sa.name
                    UNION ALL
                    SELECT ra.name AS nm, COUNT(*) AS c
                    FROM normalized_messages m
                    JOIN message_recipients mr ON mr.message_id = m.id
                    JOIN agents ra ON ra.id = mr.agent_id
                    WHERE m.created_epoch >= ?
                    GROUP BY ra.name
                ) GROUP BY nm
                """,
                (PROJECT_ID, cutoff, cutoff),
            )
            act_map = {r["nm"]: r["c"] for r in cur.fetchall()}

        if lineage is not None:
            nodes = [dict(node, act=act_map.get(node["name"], 0)) for node in lineage["nodes"]]
            for node in nodes:
                node.pop("_external_mcp_display_provider", None)
        else:
            # nodes
            retired_select = (
                "retired_at" if _has_column(con, "agents", "retired_at")
                else "NULL AS retired_at"
            )
            local_node_filter = _local_agent_filter(con)
            # A compact entry never serves a detailed request, so it skips them.
            details = "NULL AS model, NULL AS task_description" if compact and not lineage_only else "model, task_description"
            cur.execute(
                f"""
                SELECT id, name, program, {details},
                       {retired_select}, last_active_ts, inception_ts
                FROM agents
                WHERE project_id = ? AND {local_node_filter}
                """,
                (PROJECT_ID,),
            )
            nodes = []
            for r in cur.fetchall():
                last_active = _to_epoch(
                    r["last_active_ts"],
                    field="agents.last_active_ts",
                    diagnostics=diagnostics,
                )
                # Spawn uses SQL-normalized inception values below. Parse each agent
                # once here solely so a malformed value remains observable rather
                # than disappearing from the lineage without explanation.
                _to_epoch(
                    r["inception_ts"],
                    field="agents.inception_ts",
                    diagnostics=diagnostics,
                )
                nodes.append({
                    "_mail_agent_id": r["id"],
                    "name": r["name"],
                    "model": r["model"],
                    "program": r["program"],
                    "task": r["task_description"] or "",
                    "retired": r["retired_at"] is not None,
                    "last_active": last_active,
                    "act": act_map.get(r["name"], 0),
                })

        if (Path(RUNTIME_DIR) / "external-mcp").is_dir():
            try:
                from dashboard import external_mcp
            except ModuleNotFoundError:
                import external_mcp
            instance, bindings = external_mcp.project_bindings(con, RUNTIME_DIR, PROJECT_ID, for_display=True)
            for node in nodes:
                for key in ("node_kind", "mail_instance_id", "mail_agent_id"):
                    node.pop(key, None)
                fields = external_mcp.display_fields(node["_mail_agent_id"], bindings, instance)
                if fields.pop("provider", None) == "openai":
                    node["_external_mcp_display_provider"] = "openai"
                node.update(fields)

        # edges: first aggregate by identity ids, then re-aggregate by displayed
        # names. This retains the existing identity semantics without the slow
        # four-table name join on every message/recipient row.
        edges = []
        if summary is not None:
            edges = summary[2]
        elif compact and not lineage_only:
            local_pair_filter = f"{_local_agent_filter(con, 'sa')} AND {_local_agent_filter(con, 'ra')}"
            cur.execute(
                f"""WITH endpoint_pairs AS (
                       SELECT DISTINCT m.sender_id AS s, mr.agent_id AS r
                       FROM messages m
                       JOIN message_recipients mr ON mr.message_id = m.id
                       WHERE m.project_id = ?
                   )
                   SELECT DISTINCT sa.name AS source, ra.name AS target
                   FROM endpoint_pairs p
                   JOIN agents sa ON sa.id = p.s AND sa.project_id = ?
                   JOIN agents ra ON ra.id = p.r AND ra.project_id = ?
                   WHERE {local_pair_filter}""",
                (PROJECT_ID, PROJECT_ID, PROJECT_ID),
            )
            edges = [dict(r) for r in cur.fetchall()]
        elif not lineage_only:
            edge_epoch = _sql_epoch("m.created_ts")
            local_pair_filter = f"{_local_agent_filter(con, 'sa')} AND {_local_agent_filter(con, 'ra')}"
            cur.execute(
                f"""
                WITH pair AS (
                    SELECT m.sender_id AS s, mr.agent_id AS r, mr.kind AS kind,
                           COUNT(*) AS cnt,
                           MAX({edge_epoch}) AS last_ts
                    FROM messages m
                    JOIN message_recipients mr ON mr.message_id = m.id
                    WHERE m.project_id = ?
                    GROUP BY m.sender_id, mr.agent_id, mr.kind
                )
                SELECT sa.name AS source, ra.name AS target,
                       SUM(p.cnt) AS cnt, MAX(p.last_ts) AS last_ts, p.kind
                -- Resolve only observed pairs. Otherwise SQLite can enumerate
                -- every sender × recipient in the project before probing pair.
                FROM pair p
                CROSS JOIN agents sa ON sa.id = p.s AND sa.project_id = ?
                CROSS JOIN agents ra ON ra.id = p.r AND ra.project_id = ?
                WHERE {local_pair_filter}
                GROUP BY sa.name, ra.name, p.kind
                """,
                (PROJECT_ID, PROJECT_ID, PROJECT_ID),
            )
            edges = [
                {
                    "source": r["source"],
                    "target": r["target"],
                    "count": r["cnt"],
                    "last_ts": r["last_ts"],
                    "kind": r["kind"],
                }
                for r in cur.fetchall()
            ]

        if lineage is not None:
            return {**lineage, "nodes": nodes, "edges": edges}

        # spawn(親子): 各エージェントの「最古の inbound メッセージ」を見て、
        # それが high/urgent かつ 送信者が自分より古い(inception_ts が前)
        # なら その送信者を親とみなす。
        #   - 最古 inbound に限定 → spawn 時の委任タスク(子の最初の受信)を捕捉
        #   - high/urgent 限定 → 通常のやり取りを除外
        #   - 親 inception < 子 inception → 逆向き/相互エッジを構造的に排除
        #     （親は必ず子より先に存在する）
        #   - 子の状態ファイル → 単独起動のエージェントに親を誤認しない
        message_epoch = _sql_epoch("m.created_ts")
        # Keep the scan on the covering (project, sender, created_ts) index.
        # Read importance from the message row only for each child's first delivery.
        child_epoch = _sql_epoch("ra.inception_ts")
        parent_epoch = _sql_epoch("sa.inception_ts")
        local_spawn_filter = f"{_local_agent_filter(con, 'sa')} AND {_local_agent_filter(con, 'ra')}"
        spawn = []
        seen = set()
        # A projectless Mail schema has no key to record lineage against.
        try:
            project_row = con.execute("SELECT human_key FROM projects WHERE id = ?", (PROJECT_ID,)).fetchone()
        except sqlite3.OperationalError:
            project_row = None
        project_key = project_row["human_key"] if project_row else ""
        registrations = [{"id": node["_mail_agent_id"], "name": node["name"],
                          "program": node["program"]} for node in nodes]
        parents = _recorded_parents(registrations, project_key)
        parents.update(_live_parents(project_key))
        node_names = {n["name"] for n in nodes}
        for child, parent in parents.items():
            if child not in node_names:
                continue
            seen.add(child)
            if parent in node_names and child != parent:
                spawn.append({"source": parent, "target": child, "type": "spawn"})
        # Explicit launch records also resolve confirmed standalone agents. Only
        # unresolved names need mail inference; an already resolved child's
        # history is never read. The bounded parameter count supports older
        # SQLite builds; a large roster falls back to streaming, not N+1.
        remaining = node_names - seen
        if remaining:
            candidate_params = (
                tuple(sorted(remaining))
                if len(remaining) <= 900 and all(isinstance(name, str) for name in remaining)
                else ()
            )
            candidate_filter = (
                "AND ra.name IN (" + ",".join("?" for _ in candidate_params) + ")"
                if candidate_params else ""
            )
            cur.execute(
                f"""
                WITH inbound AS (
                SELECT ra.name AS child, ra.id AS child_id,
                       {message_epoch} AS ts, m.id AS message_id
                FROM agents sa
                CROSS JOIN messages m ON m.sender_id = sa.id
                CROSS JOIN message_recipients mr ON mr.message_id = m.id
                CROSS JOIN agents ra ON ra.id = mr.agent_id
                WHERE m.project_id = ?
                  AND sa.id <> mr.agent_id
                  AND m.created_ts IS NOT NULL
                  AND {local_spawn_filter}
                  {candidate_filter}
                ), ranked AS (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY child ORDER BY ts, message_id) AS pos
                    FROM inbound WHERE ts IS NOT NULL
                )
                SELECT child, sa.name AS parent, m.importance AS imp,
                       {child_epoch} AS c_inc, {parent_epoch} AS p_inc
                FROM ranked CROSS JOIN messages m ON m.id = message_id
                CROSS JOIN agents sa ON sa.id = m.sender_id
                CROSS JOIN agents ra ON ra.id = child_id
                WHERE pos = 1
                ORDER BY ts, message_id
                """,
                (PROJECT_ID, *candidate_params),
            )
            child_state_dir = os.path.join(_env_path("AGENTSTACK_RUNTIME_DIR") or RUNTIME_DIR, "child-agents")
            for r in cur:
                child = r["child"]
                if child not in remaining:
                    continue
                remaining.remove(child)  # the first valid-time inbound, delegation or not
                if (
                    (r["imp"] or "").lower() in ("high", "urgent")
                    and r["p_inc"] and r["c_inc"]
                    and r["p_inc"] < r["c_inc"]
                    and os.path.basename(child) == child
                    and os.path.isfile(os.path.join(child_state_dir, f"{child}.json"))
                ):
                    spawn.append(
                        {"source": r["parent"], "target": child,
                         "type": "spawn"}
                    )
                if not remaining:
                    break

        diagnostic_payload = diagnostics.payload()
        return {
            "nodes": nodes,
            "edges": edges,
            "spawn": spawn,
            "timestamp_diagnostics": diagnostic_payload,
            "degraded": diagnostic_payload["invalid_count"] > 0,
        }

    finally:
        if summary_snapshot and con.in_transaction:
            con.rollback()
        if owned:
            con.close()


if __name__ == "__main__":
    graph = build_graph()
    for node in graph["nodes"]:
        node.pop("_mail_agent_id", None)
        node.pop("_external_mcp_display_provider", None)
    print(json.dumps(graph, ensure_ascii=False))
