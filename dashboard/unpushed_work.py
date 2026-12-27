"""Where one agent worked, and what there is not pushed yet.

Read only, on request, for the cockpit on this computer. The places come from
the agent's file reservations (released ones included); its working folder is
often a shared checkout and says nothing about where the work is. The answer
names folders, never paths, file names or commit text.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess

MAX_PLACES = 5
MAX_SHARED_NAMES = 3
GIT_TIMEOUT = 2.0
_GLOB = re.compile(r"[*?\[]")
_DRIVER = re.compile(r"filter\.([A-Za-z0-9_-]+)\.(?:clean|process)\Z", re.IGNORECASE)


def _git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    done = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
         "-C", root, *args],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=GIT_TIMEOUT, check=True)
    if done.stderr and not done.stdout:
        # Git skips a folder it cannot read with a warning and exit 0, so an
        # empty answer means unknown. Never pass on the path it names.
        raise OSError
    return done.stdout.decode("utf-8", "replace")


def _place(pattern, seen):
    """(kind, folder) that holds a reserved path; None when it names no folder."""
    if not isinstance(pattern, str) or not os.path.isabs(pattern) or "\0" in pattern:
        return None
    path = Path(pattern)
    parts = path.parts
    cut = next((i for i, part in enumerate(parts) if _GLOB.search(part)), None)
    folder = Path(*parts[:cut]) if cut else path.parent
    if folder not in seen:
        seen[folder] = _resolve(folder)
    return seen[folder]


def _resolve(folder):
    missing = None
    for candidate in (folder, *folder.parents):
        if not candidate.is_dir():
            missing = candidate
        elif (candidate / ".git").exists():
            return "git", str(candidate)
    return ("missing", str(missing)) if missing else ("not_git", str(folder))


def _uncommitted(root):
    """True or False, or None when Git would have to run an external filter."""
    try:
        names = _git(root, "config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$").split()
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        names = []
    matches = [_DRIVER.match(name) for name in names]
    if not all(matches):
        return None
    drivers = sorted({match[1] for match in matches})
    if drivers and _git(root, "ls-files", "--", *(f":(top,attr:filter={name})" for name in drivers)):
        return None
    return bool(_git(root, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all"))


def _inspect(place):
    kind, root = place
    result = {"folder": os.path.basename(root) or root, "state": kind, "unpushed": None,
              "uncommitted": None, "detached": False, "upstream": False}
    if kind != "git":
        return result
    try:
        head = _git(root, "rev-parse", "--symbolic-full-name", "HEAD").strip()
        result["detached"] = head == "HEAD"
        if not result["detached"]:
            result["upstream"] = bool(_git(root, "for-each-ref", "--format=%(upstream)", head).strip())
        if _git(root, "remote").strip():
            result["unpushed"] = int(_git(root, "rev-list", "--count", "HEAD", "--not", "--remotes"))
        else:
            result["state"] = "no_remote"
    except (OSError, ValueError, subprocess.SubprocessError):
        return {**result, "state": "unavailable"}
    try:
        result["uncommitted"] = _uncommitted(root)
    except (OSError, subprocess.SubprocessError):
        pass
    return result


def _repository(root):
    try:
        common = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    except (OSError, subprocess.SubprocessError):
        return None
    return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")


def _shared_with(db, agent_id, place, seen):
    """Other agents that reserved files in the same place, newest first."""
    root = place[1]
    names = {}
    for name, pattern in db.execute(
            "SELECT a.name, r.path_pattern FROM file_reservations r JOIN agents a ON a.id = r.agent_id "
            "WHERE r.agent_id != ? AND r.path_pattern >= ? AND r.path_pattern < ? "
            "GROUP BY a.name, r.path_pattern ORDER BY MAX(r.id) DESC",
            (agent_id, root, root + "\U0010ffff")):
        if name not in names and _place(pattern, seen) == place:
            names[name] = True
    return list(names)


def collect(open_mail, agent_id):
    """The payload for one agent. No reservation means unknown, never zero."""
    seen, places, shared = {}, {}, {}
    with open_mail() as db:
        for (pattern,) in db.execute(
                "SELECT path_pattern FROM file_reservations WHERE agent_id = ? "
                "GROUP BY path_pattern ORDER BY MAX(id) DESC", (agent_id,)):
            if (place := _place(pattern, seen)) is not None:
                places[place] = True
        # Work can only be left in a folder that still exists, so those come first.
        ordered = sorted(places, key=lambda place: place[0] != "git")
        shown = ordered[:MAX_PLACES]
        for place in shown:
            shared[place] = _shared_with(db, agent_id, place, seen) if place[0] == "git" else []
    with ThreadPoolExecutor(max_workers=MAX_PLACES) as pool:
        rows = list(pool.map(_inspect, shown))
    folders = [row["folder"] for row in rows]
    for place, row in zip(shown, rows):
        row["repository"] = (_repository(place[1])
                             if place[0] == "git" and folders.count(row["folder"]) > 1 else None)
        row["shared_with"] = shared[place][:MAX_SHARED_NAMES]
        row["shared_more"] = len(shared[place]) - len(row["shared_with"])
    return {"known": bool(rows), "source": "file_reservations", "places": rows,
            "more": len(ordered) - len(shown),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
