"""Explicit, session-bound CI wait declarations for the legacy idle watcher.

A declaration is not inferred from terminal text or from other repository CI.
Only exact GitHub workflow run attempts are read. A durable claim is made
before the existing Mail delivery path, so uncertain delivery is not retried.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import time
import uuid

MAX_RUNS = 4
MAX_TTL = 86400
POLL_SECONDS = 60
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
REVISION = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
PENDING = frozenset(("queued", "in_progress", "waiting", "pending", "requested"))
CONCLUSIONS = frozenset(("success", "failure", "cancelled", "skipped", "timed_out",
                         "neutral", "action_required", "stale", "startup_failure"))


@dataclass(frozen=True, order=True)
class Run:
    repo: str
    run_id: int
    sha: str
    attempt: int

    def __post_init__(self):
        if (not isinstance(self.repo, str) or not REPO.fullmatch(self.repo)
                or self.repo.rsplit("/", 1)[1] in (".", "..")
                or type(self.run_id) is not int or not 1 <= self.run_id < 2**63
                or not isinstance(self.sha, str) or not SHA.fullmatch(self.sha)
                or type(self.attempt) is not int or not 1 <= self.attempt <= 1000000):
            raise ValueError("invalid CI run reference")
        object.__setattr__(self, "repo", self.repo.lower())

    @classmethod
    def parse(cls, text):
        try:
            repo, run_id, sha, attempt = text.split(":")
            if not run_id.isascii() or not run_id.isdecimal() or not attempt.isascii() or not attempt.isdecimal():
                raise ValueError
            return cls(repo, int(run_id), sha, int(attempt))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("use OWNER/REPO:RUN_ID:HEAD_SHA:ATTEMPT") from None

    def label(self):
        return f"{self.repo} run {self.run_id} attempt {self.attempt} ({self.sha})"


def parent_revision(rows, project, parent):
    """Match one live, Mail-linked parent in the exact project and generation."""
    if not isinstance(parent, str) or not NAME.fullmatch(parent) or not project:
        return None
    matches = [r for r in rows if r.get("name") == parent]
    if len(matches) != 1:
        return None
    r = matches[0]
    rev = r.get("session_action_revision")
    if (r.get("project_key") != project or r.get("running") is not True
            or r.get("mail_linked") is not True or r.get("retired_but_alive")
            or r.get("parent_agent") or not isinstance(rev, str)
            or not REVISION.fullmatch(rev)):
        return None
    return rev


@dataclass(frozen=True)
class Decision:
    state: str
    ticket: str = ""
    results: tuple = ()


class Registry:
    """One declaration per project; local same-user operator/agent boundary.

    There is no new remotely callable endpoint or credential. The roster's
    session revision is revalidated before polling and again before delivery.
    """
    def __init__(self, runtime):
        self.path = Path(runtime) / "idle-wait.sqlite3"

    def connect(self, *, create=True):
        directory = self.path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o022):
            raise ValueError("unsafe idle-wait runtime directory")
        if create:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        file = self.path.lstat()
        if (not stat.S_ISREG(file.st_mode) or file.st_uid != os.getuid()
                or file.st_mode & 0o077):
            raise ValueError("unsafe idle-wait registry")
        db = sqlite3.connect(self.path if create else self.path.absolute().as_uri() + "?mode=ro",
                             uri=not create, timeout=2)
        db.row_factory = sqlite3.Row
        if not create:
            return db
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS waits (
                project TEXT PRIMARY KEY, parent TEXT NOT NULL, revision TEXT NOT NULL,
                ticket TEXT NOT NULL, kind TEXT NOT NULL, runs TEXT NOT NULL,
                expires REAL NOT NULL, claimed INTEGER NOT NULL DEFAULT 0
            )""")
        except Exception:
            db.close()
            raise
        return db

    def register(self, project, parent, revision, kind, runs, ttl, now):
        runs = tuple(runs)
        if not all(isinstance(r, Run) for r in runs):
            raise ValueError("invalid CI run reference")
        runs = tuple(sorted(set(runs)))
        if (not isinstance(project, str) or not project or len(project) > 4096
                or not isinstance(parent, str) or not NAME.fullmatch(parent)
                or not isinstance(revision, str) or not REVISION.fullmatch(revision)
                or type(ttl) is not int or not 60 <= ttl <= MAX_TTL
                or not math.isfinite(now)
                or kind not in ("ci", "done")
                or (kind == "ci" and not 1 <= len(runs) <= MAX_RUNS)
                or (kind == "done" and runs)):
            raise ValueError("invalid wait declaration")
        # Only one attempt/SHA for a run ID in any declaration.
        if len({(r.repo, r.run_id) for r in runs}) != len(runs):
            raise ValueError("conflicting CI run references")
        packed = json.dumps([[r.repo, r.run_id, r.sha, r.attempt] for r in runs],
                            separators=(",", ":"))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM waits WHERE project=?", (project,)).fetchone()
            if (old is not None and old["parent"] == parent and old["revision"] == revision
                    and old["kind"] == kind and old["runs"] == packed):
                # Retry of the same declaration never extends its lease or rearms a claim.
                return old["ticket"]
            ticket = uuid.uuid4().hex
            db.execute("INSERT OR REPLACE INTO waits VALUES (?,?,?,?,?,?,?,0)",
                       (project, parent, revision, ticket, kind, packed, now + ttl))
            return ticket

    def get(self, project):
        try:
            db = self.connect(create=False)
        except FileNotFoundError:
            return None
        with closing(db):
            row = db.execute("SELECT * FROM waits WHERE project=?", (project,)).fetchone()
            return dict(row) if row is not None else None

    def clear(self, project, parent, revision, ticket):
        with closing(self.connect()) as db, db:
            return db.execute(
                "DELETE FROM waits WHERE project=? AND parent=? AND revision=? AND ticket=?",
                (project, parent, revision, ticket)).rowcount == 1

    def claim(self, project, parent, revision, ticket, now):
        with closing(self.connect()) as db, db:
            return db.execute(
                """UPDATE waits SET claimed=1
                   WHERE project=? AND parent=? AND revision=? AND ticket=?
                     AND kind='ci' AND claimed=0 AND expires>?""",
                (project, parent, revision, ticket, now)).rowcount == 1


def read_run(run):
    """Read only fixed status fields for one exact GitHub Actions run attempt."""
    gh = shutil.which("gh")
    if not gh:
        return None
    endpoint = f"repos/{run.repo}/actions/runs/{run.run_id}/attempts/{run.attempt}"
    try:
        p = subprocess.run(
            [gh, "api", "--hostname", "github.com", "--method", "GET", endpoint,
             "--jq", "{id,run_attempt,head_sha,status,conclusion}"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=8, check=False,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
        )
        if p.returncode or len(p.stdout) > 16384:
            return None
        row = json.loads(p.stdout)
        if (not isinstance(row, dict) or type(row.get("id")) is not int
                or row["id"] != run.run_id or type(row.get("run_attempt")) is not int
                or row["run_attempt"] != run.attempt or row.get("head_sha") != run.sha):
            return None
        status, conclusion = row.get("status"), row.get("conclusion")
        if isinstance(status, str) and status in PENDING and conclusion in (None, ""):
            return ("pending", status)
        if status == "completed" and isinstance(conclusion, str) and conclusion in CONCLUSIONS:
            return ("completed", conclusion)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return None


class Monitor:
    def __init__(self, registry, query=read_run):
        self.registry, self.query = registry, query
        self.cache = {}

    def evaluate(self, project, cfg, rows, now):
        revision = parent_revision(rows, project, cfg["parent"])
        try:
            row = self.registry.get(project)
            if (not revision or row is None or row["parent"] != cfg["parent"]
                    or row["revision"] != revision):
                return Decision("unknown")
            if not math.isfinite(row["expires"]) or row["expires"] <= now:
                return Decision("unknown")
            if (not isinstance(row["ticket"], str) or not re.fullmatch(r"[0-9a-f]{32}", row["ticket"])
                    or type(row["claimed"]) is not int or row["claimed"] not in (0, 1)):
                return Decision("unknown")
            if row["claimed"] or row["kind"] == "done":
                return Decision("done", row["ticket"])
            if row["kind"] != "ci":
                return Decision("unknown")
            runs = tuple(Run(*r) for r in json.loads(row["runs"]))
            if not 1 <= len(runs) <= MAX_RUNS:
                return Decision("unknown")
            # Bound cache size and never reuse expired results.
            self.cache = {k: v for k, v in self.cache.items() if 0 <= now - v[0] < POLL_SECONDS}
            results = []
            for run in runs:
                key = (row["ticket"], run)
                if key not in self.cache:
                    self.cache[key] = (now, self.query(run))
                result = self.cache[key][1]
                if result is None:
                    return Decision("unknown", row["ticket"])
                state, detail = result
                if state == "pending" and detail in PENDING:
                    return Decision("pending", row["ticket"])
                if state != "completed" or detail not in CONCLUSIONS:
                    return Decision("unknown", row["ticket"])
                results.append((run.label(), detail))
            return Decision("ready", row["ticket"], tuple(results))
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            return Decision("unknown")

    def claim(self, project, cfg, rows, now, ticket):
        revision = parent_revision(rows, project, cfg["parent"])
        if not revision:
            return False
        try:
            return self.registry.claim(project, cfg["parent"], revision, ticket, now)
        except (OSError, ValueError, sqlite3.Error):
            return False
