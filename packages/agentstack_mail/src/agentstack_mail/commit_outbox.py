"""Disk-backed overflow for the archive commit worker.

Only commit descriptions and archive-relative paths are stored, never Settings
or credentials. SQLite transactions publish requests before delivery returns.
Replay is at least once: Git and SQLite cannot share an atomic transaction.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import stat

OUTBOX_NAME = "agentstack-commit-outbox.sqlite3"
LOCK_NAME = "agentstack-commit-outbox.lock"


def _paths(values):
    if not isinstance(values, list) or not values:
        raise ValueError("empty or invalid archive commit paths")
    for value in values:
        if not isinstance(value, str) or not value or "\0" in value:
            raise ValueError("invalid archive commit path")
        path = PurePosixPath(value)
        if (path.is_absolute() or not path.parts or ".." in path.parts
                or any(part.lower() == ".git" for part in path.parts)
                or PureWindowsPath(value).drive or "\\" in value):
            raise ValueError("archive commit path must remain relative")
    return values


def _database(root: Path, *, create: bool):
    directory = root / ".git"
    if not stat.S_ISDIR(directory.lstat().st_mode):
        raise ValueError("archive Git metadata is not a directory")
    path = directory / OUTBOX_NAME
    if create:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("archive commit outbox is not a private regular file")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("archive commit outbox is not owner-only")
    con = sqlite3.connect(path, timeout=5)
    try:
        con.execute("PRAGMA synchronous=FULL")
        if create:
            con.execute("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, message TEXT NOT NULL, paths TEXT NOT NULL)")
        return con
    except BaseException:
        con.close()
        raise


def append(root: Path, message: str, paths: list[str]) -> int:
    payload = json.dumps(_paths(paths), ensure_ascii=False)
    with closing(_database(root, create=True)) as con, con:
        return con.execute("INSERT INTO pending(message, paths) VALUES (?, ?)", (message, payload)).lastrowid


def peek(root: Path):
    con = _database(root, create=False)
    if con is None:
        return None
    with closing(con):
        # A process can have created the file just before publishing the schema.
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending'").fetchone():
            return None
        row = con.execute("SELECT id, message, paths FROM pending ORDER BY id LIMIT 1").fetchone()
    if row is None:
        return None
    return row[0], row[1], _paths(json.loads(row[2]))


def acknowledge(root: Path, ident: int) -> None:
    with closing(_database(root, create=False)) as con, con:
        con.execute("DELETE FROM pending WHERE id = ?", (ident,))
