"""Opt-in local wait declarations. No external polling or agent delivery."""
from contextlib import closing
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
REVISION = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
TICKET = re.compile(r"[0-9a-f]{32}\Z")


def unique_rows(rows):
    # One index per roster, not one scan per wait. Duplicates stay ambiguous
    # even if only one of the matching rows is in the requested project.
    index = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        name = row.get("name")
        if isinstance(name, str):
            index[name] = row if name not in index else None
    return index


def row_revision(row, project):
    if row is None:
        return None
    revision = row.get("session_action_revision")
    if (row.get("project_key") == project and row.get("running") is True
            and row.get("mail_linked") is True and not row.get("retired_but_alive")
            and isinstance(revision, str) and REVISION.fullmatch(revision)):
        return revision
    return None


def live_revision(rows, project, agent):
    return row_revision(unique_rows(rows).get(agent), project)


class Registry:
    """Same-user local storage; declarations are bound to a live session."""
    def __init__(self, runtime):
        self.path = Path(runtime) / "declared-waits.sqlite3"

    def connect(self, *, create=False):
        directory = self.path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o022):
            raise ValueError("unsafe wait registry directory")
        if create:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise ValueError("unsafe wait registry")
        db = sqlite3.connect(self.path if create else self.path.absolute().as_uri() + "?mode=ro",
                             uri=not create, timeout=2)
        db.row_factory = sqlite3.Row
        if create:
            try:
                db.execute("""CREATE TABLE IF NOT EXISTS waits (
                    project TEXT NOT NULL, agent TEXT NOT NULL, revision TEXT NOT NULL,
                    ticket TEXT NOT NULL UNIQUE, reason TEXT NOT NULL, deadline REAL NOT NULL,
                    notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(project, agent)
                )""")
            except Exception:
                db.close()
                raise
        return db

    def begin(self, project, agent, revision, reason, ttl, now):
        if (not isinstance(project, str) or not project or len(project) > 4096
                or not isinstance(agent, str) or not NAME.fullmatch(agent)
                or not isinstance(revision, str) or not REVISION.fullmatch(revision)
                or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 240
                or any(not c.isprintable() for c in reason)
                or type(ttl) is not int or not 1 <= ttl <= 86400
                or not math.isfinite(now)):
            raise ValueError("invalid wait declaration")
        reason = reason.strip()
        with closing(self.connect(create=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM waits WHERE project=? AND agent=?",
                             (project, agent)).fetchone()
            if old is not None and old["revision"] == revision:
                if old["reason"] == reason:
                    return old["ticket"]  # retries never extend or rearm
                raise ValueError("close the existing wait before registering another")
            ticket = uuid.uuid4().hex
            db.execute("INSERT OR REPLACE INTO waits VALUES (?,?,?,?,?,?,0)",
                       (project, agent, revision, ticket, reason, now + ttl))
            return ticket

    def close(self, project, agent, ticket):
        if not isinstance(ticket, str) or not TICKET.fullmatch(ticket):
            return False
        try:
            with closing(self.connect()) as db:
                if db.execute("SELECT 1 FROM waits WHERE project=? AND agent=? AND ticket=?",
                              (project, agent, ticket)).fetchone() is None:
                    return False
        except FileNotFoundError:
            return False
        with closing(self.connect(create=True)) as db, db:
            return db.execute("DELETE FROM waits WHERE project=? AND agent=? AND ticket=?",
                              (project, agent, ticket)).rowcount == 1

    def list(self, project):
        try:
            with closing(self.connect()) as db:
                return [dict(r) for r in db.execute(
                    "SELECT * FROM waits WHERE project=? ORDER BY agent", (project,))]
        except FileNotFoundError:
            return []

    def claim_overdue(self, wait, now):
        # Claim before notifying; uncertain notification is never retried.
        with closing(self.connect(create=True)) as db, db:
            return db.execute("""UPDATE waits SET notified=1
                WHERE project=? AND agent=? AND revision=? AND ticket=?
                  AND notified=0 AND deadline<=?""",
                (wait["project"], wait["agent"], wait["revision"],
                 wait["ticket"], now)).rowcount == 1

    def current(self, project, rows, now):
        if not math.isfinite(now):
            return []
        result = []
        index = unique_rows(rows)
        for wait in self.list(project):
            row = index.get(wait["agent"])
            if row_revision(row, project) != wait["revision"]:
                continue
            if not math.isfinite(wait["deadline"]):
                continue
            result.append({**wait, "state": row.get("act_state"),
                           "overdue": wait["deadline"] <= now})
        return result


class Monitor:
    """Called from the existing idle-watch tick, never from a new timer."""
    def __init__(self, registry, notify, log):
        self.registry, self.notify, self.log = registry, notify, log
        self.last = {}

    def tick(self, project, cfg, rows, now):
        current = self.registry.current(project, rows, now)
        summary = tuple((r["agent"], r["ticket"], r["reason"], r["deadline"])
                        for r in current)
        if self.last.get(project) != summary:
            self.last[project] = summary
            self.log.info("declared-waits: %s: %s", project,
                          [(agent, reason, deadline) for agent, _, reason, deadline in summary])
        for wait in current:
            if wait["state"] == "wait" and wait["overdue"] and not wait["notified"]:
                if self.registry.claim_overdue(wait, now):
                    self.notify(project, wait)
