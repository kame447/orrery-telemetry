"""Bounded, read-only Mail Reader projection for the three admitted read paths."""

from collections import OrderedDict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time


CAPABILITY = "mail_node_history"
NODE_KIND = "external_mcp"
RECORD_KIND = "orrery-external-mcp-node-v1"
PC_ROUTE = "/api/mail/node-history"
MOBILE_ROUTE = "/api/mobile-mail-node-history"
INSTANCE = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z")
CURSOR = re.compile(r"[0-9a-f]{32}\Z")
PAGE_BYTES = 240 * 1024
MAX_RECIPIENTS = 1000
WORK_CHECK_INTERVAL = 1000
MAX_WORK_STEPS = 500_000
MAX_WORK_SECONDS = 2


def instance_id(value):
    return value.replace("-", "") if isinstance(value, str) and INSTANCE.fullmatch(value) else None


def load_bindings(root, mode, instance, project_id=None):
    """Return agent IDs for one authoritative Mail source, using only its private records."""
    return set(_binding_sources(root, mode, instance, project_id))


def load_display_bindings(root, mode, instance, project_id=None):
    """Project a provider only for the verified binding written by the ChatGPT gateway."""
    sources = _binding_sources(root, mode, instance, project_id)
    # This reserved record is produced by write_reader_binding after preflight.
    # Its filename is not evidence without the same validation and unique ID below.
    return {aid: "openai" if source == "chatgpt-mcp.json" else "" for aid, source in sources.items()}


def _binding_sources(root, mode, instance, project_id):
    identity = instance_id(instance)
    if identity is None:
        return {}
    root = Path(root)
    records = {}
    try:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return {}
        for entry in root.glob("*.json"):
            try:
                fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                        continue
                    value = json.loads(stream.read(2049))
                if (not isinstance(value, dict)
                        or set(value) != {"kind", "node_kind", "scope_mode", "mail_instance_id", "project_id", "mail_agent_id"}
                        or value["kind"] != RECORD_KIND or value["node_kind"] != NODE_KIND
                        or value["scope_mode"] != mode or instance_id(value["mail_instance_id"]) != identity
                        or type(value["project_id"]) is not type(project_id) or value["project_id"] != project_id
                        or type(value["mail_agent_id"]) is not int or not 0 < value["mail_agent_id"] < 2**63):
                    continue
                aid = value["mail_agent_id"]
                records[aid] = None if aid in records else entry.name
            except (OSError, ValueError):
                continue
    except (OSError, AttributeError):
        return {}
    return {aid: source for aid, source in records.items() if source is not None}


class ReadError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


def parse(query, *, global_view=False):
    allowed = {"mail_instance_id", "mail_agent_id", "limit", "cursor"}
    if global_view:
        allowed.add("view_as_agent_id")
    if set(query) - allowed or any(len(v) != 1 for v in query.values()):
        raise ReadError(400, "invalid_mail_query")

    def number(key, maximum, default=""):
        raw = query.get(key, [default])[0]
        if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > maximum:
            raise ReadError(400, "invalid_mail_query")
        return int(raw)

    instance = query.get("mail_instance_id", [""])[0]
    if not INSTANCE.fullmatch(instance):
        raise ReadError(400, "invalid_mail_query")
    cursor = query.get("cursor", [None])[0]
    if cursor is not None and not CURSOR.fullmatch(cursor):
        raise ReadError(410, "mail_cursor_unavailable")
    return dict(mail_instance_id=instance, mail_agent_id=number("mail_agent_id", 2**63-1),
                cursor=cursor, limit=number("limit", 50, "30"),
                viewpoint=number("view_as_agent_id", 2**63-1) if global_view else None)


def iso(raw):
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = datetime.fromtimestamp(raw / 1_000_000, timezone.utc)
    else:
        value = datetime.fromisoformat(raw)
        value = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _stamp(column):
    # Keep full precision in INTEGER microsecond and ISO TEXT stores. Strip
    # the fractional component before strftime so SQLite's millisecond
    # rounding cannot move the base second over the boundary.
    dot = f"instr({column}, '.')"
    tail = f"substr({column}, {dot}+1)"
    fraction = f"(length({tail}) - length(ltrim({tail},'0123456789')))"
    whole = f"(substr({column},1,{dot}-1) || substr({tail},{fraction}+1))"
    return f"""CASE typeof({column})
        WHEN 'integer' THEN {column}
        WHEN 'real' THEN CAST({column} AS INTEGER)
        WHEN 'text' THEN CASE WHEN {dot}=0 THEN CAST(strftime('%s',{column}) AS INTEGER)*1000000
            ELSE CAST(strftime('%s',{whole}) AS INTEGER)*1000000
                + CAST(substr(substr({tail},1,{fraction}) || '000000',1,6) AS INTEGER) END
        END"""


class Cursors:
    def __init__(self):
        self._items = OrderedDict()
        self._lock = threading.Lock()

    def resolve(self, key, scope):
        with self._lock:
            value = self._items.get(key)
            if value is None or value[0] <= time.monotonic() or value[1] != scope:
                raise ReadError(410, "mail_cursor_unavailable")
            return value[2]

    def issue(self, scope, boundary):
        with self._lock:
            key = secrets.token_hex(16)
            self._items[key] = (time.monotonic() + 600, scope, boundary)
            if len(self._items) > 256:
                self._items.popitem(last=False)
            return key


CURSORS = Cursors()


class ReadBudget:
    """Limit SQLite VM work across a page even when a query needs a sort."""

    def __init__(self):
        self.deadline = time.monotonic() + MAX_WORK_SECONDS
        self.steps = 0
        self.exhausted = False

    def check(self):
        self.steps += WORK_CHECK_INTERVAL
        self.exhausted = self.steps >= MAX_WORK_STEPS or time.monotonic() >= self.deadline
        return int(self.exhausted)


class Page:
    """Build bound SELECT statements for a single verified source transaction."""

    def __init__(self, target, instance, limit, cursor, *, scope, project=None, viewer=None, party_filter=None):
        self.instance = instance
        self.target = target
        self.limit = limit
        self.scope = (CAPABILITY, 1, scope, instance, project, viewer, target)
        boundary = CURSORS.resolve(cursor, self.scope) if cursor else (None, None)
        self.bind = dict(target=target, project=project, viewer=viewer, stamp=boundary[0], mid=boundary[1],
                         count=limit + 1, recipients=MAX_RECIPIENTS + 1)
        self.global_view = project is None
        self.has_viewer = viewer is not None
        self.party_filter = party_filter

    def _party_scope(self, alias):
        project = "" if self.global_view else f" AND {alias}.project_id=:project"
        return project + (f" AND ({self.party_filter(alias)})" if self.party_filter else "")

    def _recipient_visibility(self, alias):
        public = f"{alias}.kind IN ('to','cc')"
        if not self.has_viewer:
            return public
        return f"({public} OR ({alias}.kind='bcc' AND {alias}.agent_id=:viewer))"

    def _visible(self, alias):
        # An unauthorized recipient cannot admit a message on behalf of either
        # the target or the viewer. Legacy project readers only see To/CC.
        project = f" AND {alias}.project_id=:project" if not self.global_view else ""
        sender = self._party_scope("sa")
        recipient = self._party_scope("ra")
        target_match = f"AND ({alias}.sender_id=:target OR r.agent_id=:target)"
        viewer_match = ""
        if self.has_viewer:
            viewer_match = f"""AND ({alias}.sender_id=:viewer OR EXISTS (
                SELECT 1 FROM message_recipients v WHERE v.message_id={alias}.id AND v.agent_id=:viewer
                AND {self._recipient_visibility('v')}))"""
        return f"""EXISTS (SELECT 1 FROM agents sa WHERE sa.id={alias}.sender_id{sender})
            {project} {viewer_match}
            AND EXISTS (SELECT 1 FROM message_recipients r JOIN agents ra ON ra.id=r.agent_id{recipient}
                WHERE r.message_id={alias}.id AND {self._recipient_visibility('r')} {target_match})"""

    def select_ids(self):
        # An ID can be reached by both branches for a self-addressed message.
        # Deduplicate before applying visibility, the cursor and SQL LIMIT.
        # Keep candidate on the outer side of the join: a small target history
        # should use message PK lookups instead of scanning the whole project.
        outgoing_scope = "" if self.global_view else " AND project_id=:project"
        return f"""WITH candidate(id) AS (
            SELECT id FROM messages WHERE sender_id=:target{outgoing_scope}
            UNION
            SELECT r.message_id FROM message_recipients r WHERE r.agent_id=:target AND {self._recipient_visibility('r')}
        ), visible AS (
            SELECT m.id, {_stamp('m.created_ts')} AS stamp
            FROM candidate CROSS JOIN messages m ON m.id=candidate.id WHERE {self._visible('m')}
        ) SELECT id,stamp FROM visible WHERE stamp IS NOT NULL
            AND (:stamp IS NULL OR stamp<:stamp OR (stamp=:stamp AND id<:mid))
            ORDER BY stamp DESC,id DESC LIMIT :count"""

    def select_content(self, ids):
        slots = self._ids(ids)
        reply = f"""CASE WHEN EXISTS (SELECT 1 FROM messages p WHERE p.id=m.reply_to AND {self._visible('p')})
                     THEN m.reply_to END""" if self.global_view else "NULL"
        return f"""SELECT m.id,m.sender_id,sa.name,substr(m.subject,1,513),
            substr(CAST(m.body_md AS BLOB),1,65536),length(CAST(m.body_md AS BLOB)),m.ack_required,{reply}
            FROM messages m JOIN agents sa ON sa.id=m.sender_id WHERE m.id IN ({slots})"""

    def select_recipients(self, ids):
        slots = self._ids(ids)
        party_scope = self._party_scope("a")
        statuses = "r.read_ts,r.ack_ts,NULL"
        if self.has_viewer:
            # A Mail viewpoint can see its own receipt. The legacy project
            # operator keeps the evidence available through edge-messages.
            notified = """CASE WHEN r.agent_id=:viewer AND substr(r.notification_fact,1,10)='delivered:'
                            THEN substr(r.notification_fact,11) END""" if self.global_view else "NULL"
            statuses = f"""CASE WHEN r.agent_id=:viewer THEN r.read_ts END,
                CASE WHEN r.agent_id=:viewer THEN r.ack_ts END,{notified}"""
        return f"""SELECT r.message_id,r.agent_id,a.name,r.kind,{statuses}
            FROM message_recipients r JOIN agents a ON a.id=r.agent_id{party_scope}
            WHERE {self._recipient_visibility('r')} AND r.message_id IN ({slots})
            ORDER BY r.message_id,r.agent_id LIMIT :recipients"""

    def _ids(self, ids):
        for index, mid in enumerate(ids):
            self.bind[f"picked{index}"] = mid
        return ",".join(f":picked{i}" for i in range(len(ids)))

    def render(self, picked, bodies, recipients):
        if len(recipients) > MAX_RECIPIENTS:
            raise ReadError(503, "mail_page_unavailable")
        by_id = dict()
        for mid, aid, name, kind, read, ack, notified in recipients:
            by_id.setdefault(mid, []).append(dict(mail_agent_id=aid, name=name, kind=kind,
                                                read_ts=iso(read), ack_ts=iso(ack), notified_ts=iso(notified)))
        messages = []
        remaining = PAGE_BYTES
        boundary = None
        content = {row[0]: row for row in bodies}
        for mid, stamp in picked[:self.limit]:
            _, sender, name, subject, raw, raw_size, ack, parent = content[mid]
            body = raw.decode("utf-8", errors="ignore")
            audience = by_id.get(mid, [])
            received = any(r["mail_agent_id"] == self.target for r in audience)
            direction = ("both" if received else "outgoing") if sender == self.target else "incoming"
            item = dict(id=mid, direction=direction, sender=dict(mail_agent_id=sender, name=name),
                        recipients=audience, created_at=iso(stamp), subject=subject[:512], body_md=body,
                        subject_truncated=len(subject)>512, body_truncated=len(body.encode())<raw_size,
                        ack_required=bool(ack), reply_to=parent)
            remaining -= len(json.dumps(item))
            if remaining < 0:
                if not messages:
                    raise ReadError(503, "mail_page_unavailable")
                break
            messages.append(item)
            boundary = (stamp, mid)
        next_cursor = CURSORS.issue(self.scope, boundary) if len(messages) < len(picked) else None
        return dict(ok=True, target=dict(mail_instance_id=self.instance, mail_agent_id=self.target),
                    observed_at=iso(datetime.now(timezone.utc).isoformat()), messages=messages,
                    next_cursor=next_cursor)

    def read(self, con):
        budget = ReadBudget()
        con.set_progress_handler(budget.check, WORK_CHECK_INTERVAL)
        try:
            picked = con.execute(self.select_ids(), self.bind).fetchall()
            ids = [row[0] for row in picked[:self.limit]]
            bodies = con.execute(self.select_content(ids), self.bind).fetchall() if ids else []
            recipients = con.execute(self.select_recipients(ids), self.bind).fetchall() if ids else []
        except sqlite3.OperationalError:
            if budget.exhausted:
                raise ReadError(503, "mail_page_unavailable") from None
            raise
        finally:
            con.set_progress_handler(None, 0)
        return self.render(picked, bodies, recipients)
