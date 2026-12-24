"""Folders offered for a new agent, limited to the configured spawn roots."""

from __future__ import annotations

import os
import threading
import time
import unicodedata
from collections import deque
from urllib.parse import parse_qs


def _spawn_roots() -> list[str]:
    raw_roots = os.environ.get("AGENTSTACK_SPAWN_ROOTS", "").split(":")
    roots = raw_roots if any(raw_roots) else [os.path.expanduser("~")]
    return [os.path.realpath(os.path.expanduser(root)) for root in roots if os.path.isdir(os.path.expanduser(root))]


def _is_within_root(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


_SPAWN_DIR_SUGGESTION_CAP = 500


def _valid_spawn_path_text(path):
    return isinstance(path, str) and all(ord(char) >= 32 and ord(char) != 127 for char in path)


def _resolve_spawn_directory(raw_path: str, *, roots: list[str] | None = None) -> tuple[str, str] | None:
    """Return the canonical path and its most specific configured root."""
    if roots is None:
        roots = _spawn_roots()
    raw_path = "" if raw_path is None else raw_path
    if not roots or not _valid_spawn_path_text(raw_path) or ".." in raw_path.split(os.sep):
        return None
    target = os.path.realpath(os.path.expanduser(raw_path or roots[0]))
    allowed_roots = [root for root in roots if _is_within_root(target, root)]
    if not allowed_roots or not os.path.isdir(target):
        return None
    return target, max(allowed_roots, key=len)


def _spawn_root_matches(path) -> bool:
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    resolved = _resolve_spawn_directory(path)
    return resolved is not None and resolved[0] == path


def _spawn_root_error() -> str:
    roots = ", ".join(_spawn_roots()) or "none"
    return f"Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS: {roots}"


def spawn_directory_suggestions(raw_path: str, *, mode: str = '') -> dict:
    """List visible child directories without allowing traversal outside configured roots."""
    roots = _spawn_roots()
    resolved = _resolve_spawn_directory(raw_path, roots=roots)
    scope = {"roots": roots} if mode else {}
    if mode and (home := _resolve_spawn_directory("~", roots=roots)) is not None:
        scope["home"] = home[0]
    if resolved is None:
        return {"path": None, "dirs": [], **scope}
    target, root = resolved
    if mode == 'scope':
        return {"path": target, "dirs": [], **scope}
    dirs: list[dict[str, str]] = []
    try:
        with os.scandir(target) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    real_entry = os.path.realpath(entry.path)
                    if entry.is_dir(follow_symlinks=True) and _is_within_root(real_entry, root):
                        dirs.append({"name": entry.name, "path": real_entry})
                except OSError:
                    continue
    except OSError:
        return {"path": target, "dirs": [], **scope}
    dirs.sort(key=lambda item: item["name"].lower())
    # The page filters these by the typed prefix, so the cap must be large
    # enough to hold a whole directory listing: capped at 20, a vault with
    # 25 top-level folders could never suggest the last five, whatever was typed.
    return {"path": target, "dirs": dirs[:_SPAWN_DIR_SUGGESTION_CAP], "truncated": len(dirs) > _SPAWN_DIR_SUGGESTION_CAP, **scope}


def _spawn_directory_suggestions_query(raw_query: str, *, strict: bool = False) -> dict:
    fields = parse_qs(raw_query, keep_blank_values=True)
    mode = (fields.get('mode') or [''])[0]
    if (strict or 'mode' in fields) and (set(fields) - {'path', 'mode'}
            or any(len(values) != 1 for values in fields.values())
            or 'mode' in fields and (mode not in {'scope', 'browse'}
                or len((fields.get('path') or [''])[0]) > 4096)):
        raise ValueError('QUERY_INVALID')
    if not strict and 'mode' not in fields:
        path = next((value for value in fields.get('path', []) if value), '')
        return spawn_directory_suggestions(path)
    return spawn_directory_suggestions((fields.get('path') or [''])[0], mode=mode)


def _spawn_directory_presets() -> list[str]:
    raw_dirs = os.environ.get("AGENTSTACK_SPAWN_DIRS", "").split(":")
    return [value for value in raw_dirs if value]


_SPAWN_SEARCH_DEPTH = 4
_SPAWN_SEARCH_ENTRY_CAP = 12_000
_SPAWN_SEARCH_RESULT_CAP = 30
_SPAWN_SEARCH_TTL = 20
_SPAWN_SEARCH_SKIP = {"library", "node_modules", "__pycache__", "venv", "vendor"}
_SPAWN_SEARCH_LOCK = threading.Lock()
_spawn_search_cache = None


def _spawn_search_visible(name: str) -> bool:
    return not name.startswith(".") and name.casefold() not in _SPAWN_SEARCH_SKIP


def _index_spawn_directories(roots: tuple[str, ...]) -> tuple[set[str], bool]:
    seen = set(roots)
    pending = deque((root, 0) for root in roots)
    examined = 0
    while pending:
        path, depth = pending.popleft()
        try:
            # A previously queued directory may have been replaced by a symlink.
            if os.path.realpath(path) != path:
                continue
            with os.scandir(path) as entries:
                for entry in entries:
                    examined += 1
                    if examined > _SPAWN_SEARCH_ENTRY_CAP:
                        return seen, True
                    if not _spawn_search_visible(entry.name) or entry.path in seen:
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    seen.add(entry.path)
                    if depth + 1 < _SPAWN_SEARCH_DEPTH:
                        pending.append((entry.path, depth + 1))
        except OSError:
            continue
    return seen, False


def spawn_directory_search(query: str, under: str | None = None) -> dict:
    """Match directory basenames within the configured scope or one allowed subtree."""
    query = unicodedata.normalize("NFC", query.strip()).casefold()
    if not query and under is None:
        return {"dirs": [], "truncated": False}
    target = None
    if under is not None:
        resolved = _resolve_spawn_directory(under) if under else None
        if resolved is None:
            raise ValueError("QUERY_INVALID")
        target, root = resolved
        parts = os.path.relpath(target, root).split(os.sep) if target != root else []
        if any(not _spawn_search_visible(part) for part in [os.path.basename(root), *parts]):
            return {"dirs": [], "truncated": False}
        scope = (target,)
    else:
        roots = set(_spawn_roots())
        roots.update(os.path.realpath(os.path.expanduser(preset))
                     for preset in _spawn_directory_presets()
                     if os.path.isdir(os.path.expanduser(preset)))
        scope = tuple(sorted(root for root in roots if _spawn_search_visible(os.path.basename(root))))
    if not query:
        return {"dirs": [], "truncated": False}

    global _spawn_search_cache
    with _SPAWN_SEARCH_LOCK:
        if (_spawn_search_cache is None or _spawn_search_cache[0] != scope
                or time.monotonic() >= _spawn_search_cache[1]):
            paths, truncated = _index_spawn_directories(scope)
            _spawn_search_cache = (scope, time.monotonic() + _SPAWN_SEARCH_TTL, paths, truncated)
        _, _, paths, truncated = _spawn_search_cache

    matches = []
    for path in paths:
        if path == target:
            continue
        name = os.path.basename(path) or path
        folded = unicodedata.normalize("NFC", name).casefold()
        if query in folded:
            matches.append((not folded.startswith(query), folded, path, name))
    matches.sort()
    return {
        "dirs": [{"name": name, "path": path} for _, _, path, name in matches[:_SPAWN_SEARCH_RESULT_CAP]],
        "truncated": truncated or len(matches) > _SPAWN_SEARCH_RESULT_CAP,
    }


def _spawn_directory_search_query(raw_query: str) -> dict:
    fields = parse_qs(raw_query, keep_blank_values=True)
    if ("q" not in fields or set(fields) - {"q", "under"}
            or any(len(values) != 1 for values in fields.values())
            or len(fields["q"][0]) > 255
            or len(fields.get("under", [""])[0]) > 4096):
        raise ValueError("QUERY_INVALID")
    return spawn_directory_search(fields["q"][0], fields.get("under", [None])[0])
