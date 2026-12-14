"""Opt-in local wait declarations. No external polling or agent delivery."""
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import uuid

NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
REVISION = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
TICKET = re.compile(r"[0-9a-f]{32}\Z")
INSTANCE = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z")
AGENT_ID = re.compile(r"[1-9][0-9]{0,18}\Z")


def instance_id(value):
    return value.replace("-", "") if isinstance(value, str) and INSTANCE.fullmatch(value) else None


def agent_key(value):
    if type(value) is int and 0 < value < 2**63:
        return str(value)
    if isinstance(value, str) and AGENT_ID.fullmatch(value) and int(value) < 2**63:
        return value
    return None


def unique_rows(rows, *, instance=False):
    # One index per roster, not one scan per wait. Duplicates stay ambiguous
    # even if only one of the matching rows is in the requested project.
    index = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        if instance:
            value = row.get("mail_agent_id")
            key = agent_key(value) if type(value) is int else None
        else:
            key = row.get("name")
        if isinstance(key, str):
            index[key] = row if key not in index else None
    return index


def row_revision(row, project, *, instance=False, fresh=False):
    if row is None:
        return None
    revision = row.get("session_action_revision")
    if instance:
        observation = row.get("observation")
        bound = (instance_id(row.get("mail_instance_id")) == project
                 and isinstance(observation, dict) and observation.get("state") == "observed"
                 and row.get("node_kind") != "external_mcp")
        if fresh:
            # Fresh roster proves live launch identity, not activity.
            # A declaration may bind to that launch; a deadline check must
            # obtain separate, current activity evidence before reporting.
            age = observation.get("age_ms") if isinstance(observation, dict) else None
            bound = (bound and type(age) is int and 0 <= age < 5000
                     and row.get("retired") is False
                     and row.get("native_launch_unended") is True
                     and isinstance(revision, str)
                     and re.fullmatch(r"[0-9a-f]{64}", revision) is not None)
        else:
            bound = bound and row.get("act_state") in ("work", "wait", "ask", "question")
    else:
        bound = row.get("project_key") == project and row.get("mail_linked") is True
    if (bound and row.get("running") is True and not row.get("retired_but_alive")
            and not row.get("retired")
            and isinstance(revision, str) and REVISION.fullmatch(revision)):
        return revision
    return None


def live_revision(rows, project, agent, *, instance=False, fresh=False):
    return row_revision(unique_rows(rows, instance=instance or fresh).get(agent), project,
                        instance=instance or fresh, fresh=fresh)


class Registry:
    """Same-user local storage; declarations are bound to a live session."""
    def __init__(self, runtime, *, instance=False, fresh=False):
        self.instance = instance or fresh
        self.fresh = fresh
        filename = ("declared-fresh-waits.sqlite3" if fresh else
                    "declared-instance-waits.sqlite3" if instance else "declared-waits.sqlite3")
        self.path = Path(runtime) / filename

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
                or not isinstance(agent, str)
                or (instance_id(project) != project or agent_key(agent) != agent
                    if self.instance else not NAME.fullmatch(agent))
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
        index = unique_rows(rows, instance=self.instance)
        for wait in self.list(project):
            row = index.get(wait["agent"])
            if row_revision(row, project, instance=self.instance, fresh=self.fresh) != wait["revision"]:
                continue
            if not math.isfinite(wait["deadline"]):
                continue
            current = {**wait, "state": None if self.fresh else row.get("act_state"),
                       "overdue": wait["deadline"] <= now}
            if self.instance:
                current.update(mail_instance_id=project, mail_agent_id=int(wait["agent"]))
                name = row.get("name")
                if isinstance(name, str) and NAME.fullmatch(name):
                    current["name"] = name
            result.append(current)
        return result


class Display:
    """Bounded local-only projection of the existing monitor's last observation.

    A browser read never opens the registry or captures a pane. Keep only
    current wait evidence; do not expose tickets or internal project paths.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._scopes = {}

    def clear(self, scope=None):
        with self._lock:
            if scope is None:
                self._scopes.clear()
            else:
                self._scopes.pop(scope, None)

    def publish(self, scope, cfg, records, now):
        entries = {}
        for row in records:
            if row["state"] != "wait" or not math.isfinite(row["deadline"]):
                continue
            item = {"deadline": row["deadline"]}
            reason = row.get("reason")
            if (cfg.get("display_reason") is True and isinstance(reason, str)
                    and 1 <= len(reason) <= 240 and reason.isprintable()):
                item["reason"] = reason
            entries[row["agent"]] = (row["revision"], item)
        with self._lock:
            self._scopes[scope] = (now, cfg["stale"],
                                   min(cfg["stale"], 2 * cfg["poll"]), entries)

    def overlay(self, body, now):
        with self._lock:
            snapshots = dict(self._scopes)
        if not snapshots or not math.isfinite(now):
            return body
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                return body
            ts = float(payload["ts"])
            rows = payload["agents"]
            instance = payload.get("scope_mode") == "instance"
            if (not instance and payload.get("scope_mode") != "project"
                    or payload.get("error") or payload.get("degraded")
                    or payload.get("truncated") or payload.get("observation_truncated")
                    or payload.get("ok") is False or not isinstance(rows, list)
                    or any(not isinstance(row, dict) for row in rows)):
                return body
            identity = instance_id(payload.get("mail_instance_id")) if instance else None
            if instance and identity is None:
                return body
            index = unique_rows(rows, instance=instance)
            changed = False
            for key, row in index.items():
                if row is None or row.get("act_state") != "wait":
                    continue
                scope = identity if instance else row.get("project_key")
                if not isinstance(scope, str):
                    continue
                snapshot = snapshots.get(scope)
                if snapshot is None:
                    continue
                observed, stale, lifetime, entries = snapshot
                if not (0 <= now - observed <= lifetime and 0 <= now - ts <= stale):
                    continue
                entry = entries.get(key)
                if entry is None:
                    continue
                revision, item = entry
                if row_revision(row, scope, instance=instance) != revision:
                    continue
                row["declared_wait"] = {**item, "overdue": now >= item["deadline"]}
                changed = True
            if changed:
                return json.dumps(payload, ensure_ascii=False).encode()
        except (ValueError, TypeError, KeyError, OverflowError):
            pass
        return body


class Monitor:
    """Called from the existing idle-watch tick, never from a new timer."""
    def __init__(self, registry, notify, log, *, display=None):
        self.registry, self.notify, self.log = registry, notify, log
        self.display = display
        self.last = {}

    def tick(self, project, cfg, rows, now):
        try:
            current = self.registry.current(project, rows, now)
            if self.display is not None:
                self.display.publish(project, cfg, current, now)
        except Exception:
            if self.display is not None:
                self.display.clear(project)
            raise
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
