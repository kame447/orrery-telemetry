"""One recipient's Mail read receipt, without reading message content.

The watcher needs to know whether a notification it could not confirm was
already consumed by the recipient.  This is a single-row receipt lookup, not
an inbox read: no body, subject, sender or attachment is selected.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys


def database_path() -> Path:
    configured = os.environ.get('AGENTSTACK_MAIL_DB', '').strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / '.agentstack' / 'mail' / 'storage.sqlite3'


def read_state(agent, message_id, *, database=None):
    """Return ``read``, ``unread``, or ``None`` when the receipt is unknown."""
    if not isinstance(agent, str) or not agent:
        return None
    if isinstance(message_id, bool):
        return None
    try:
        number = int(message_id)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    path = Path(database).expanduser() if database is not None else database_path()
    try:
        connection = sqlite3.connect(
            Path(path).expanduser().absolute().as_uri() + '?mode=ro',
            uri=True, timeout=2)
    except (sqlite3.Error, OSError):
        return None
    try:
        row = connection.execute(
            'SELECT r.read_ts, r.ack_ts FROM messages m '
            'JOIN message_recipients r ON r.message_id = m.id '
            'JOIN agents a ON a.id = r.agent_id '
            'WHERE m.id = ? AND a.name = ? '
            # Legacy names are unique only within a project. A receipt for
            # one matching row cannot establish which same-name agent owns
            # the watcher target, even if only one is a message recipient.
            'AND (SELECT COUNT(*) FROM agents WHERE name = ?) = 1',
            (number, agent, agent),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if row is None:
        return None
    return 'read' if row[0] or row[1] else 'unread'


def unnotified_unread(agent, state_file, *, database=None):
    """``(unread, unknown)`` among notices withdrawn while ``agent`` had no session.

    Reads the watcher's ``notify-state.json`` and the receipts; changes neither.
    """
    try:
        data = json.loads(Path(state_file).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return 0, 0
    except (OSError, ValueError):
        return 0, 1
    if not isinstance(data, dict):
        return 0, 1
    unread = unknown = 0
    for entry in data.values():
        if (not isinstance(entry, dict) or entry.get('agent') != agent
                or entry.get('last_result') != 'session_not_found'):
            continue
        state = read_state(agent, entry.get('msg_key'), database=database)
        unread += state == 'unread'
        unknown += state is None
    return unread, unknown


def _positive_mail_id(value):
    # The watcher stores canonical decimal message keys. Non-ID fallback
    # keys and values outside SQLite's signed INTEGER range are unknown.
    if type(value) is str:
        if (not value or len(value) > 19 or not value.isascii()
                or not value.isdecimal() or value[0] == '0'):
            return None
        value = int(value)
    return value if type(value) is int and 0 < value <= 2**63 - 1 else None


def _mail_created_utc(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}'
            r'(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?', value):
        raise ValueError('invalid Mail creation timestamp')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    # AgentStackUTCDateTime normalizes legacy naive database values to UTC.
    if stamp.utcoffset() is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def unnotified_unread_between(agent, state_file, *, database, instance_id,
                              agent_id, project_id, previous_open, current_open):
    """Count current unread withdrawn notices whose Mail arrived in (previous, current].

    None means unknown; 0 means no eligible retained record. The caller must
    already have proved that this state file and both confirmed open events
    belong to the same Mail instance and owner. project_id must be the
    canonical project from the existing origin-aware inbox resolution.
    A legacy notice is name-keyed, not instance-keyed, so this function
    cannot establish that provenance or resolve a stale project alias.
    No read/ACK, retention or open watermark is changed.
    """
    if (not isinstance(agent, str) or not agent
            or not isinstance(instance_id, str) or not instance_id
            or type(agent_id) is not int or _positive_mail_id(agent_id) is None
            or type(project_id) is not int or _positive_mail_id(project_id) is None):
        return None
    try:
        if (not isinstance(previous_open, datetime) or previous_open.utcoffset() is None
                or not isinstance(current_open, datetime) or current_open.utcoffset() is None):
            return None
        previous = previous_open.astimezone(timezone.utc)
        current = current_open.astimezone(timezone.utc)
        if previous >= current:
            return None
        data = json.loads(Path(state_file).read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return None
        ids = set()
        for key, entry in data.items():
            if not isinstance(entry, dict):
                return None
            if entry.get('agent') != agent:
                if key.startswith(f'{agent}:'):
                    return None
                continue
            result = entry.get('last_result')
            if not isinstance(result, str) or not result:
                return None
            if result != 'session_not_found':
                continue
            number = _positive_mail_id(entry.get('msg_key'))
            if number is None or key != f'{agent}:{number}':
                return None
            ids.add(number)
        path = Path(database).expanduser().absolute()
        connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
    except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error):
        return None
    try:
        # All receipt/identity checks use the same read snapshot.
        connection.execute('BEGIN')
        instance = connection.execute(
            'SELECT instance_id FROM mail_instances WHERE id = 1').fetchall()
        owners = connection.execute(
            'SELECT id, project_id FROM agents WHERE name = ?', (agent,)).fetchall()
        if instance != [(instance_id,)] or owners != [(agent_id, project_id)]:
            return None
        unread = 0
        ids = sorted(ids)
        for offset in range(0, len(ids), 500):
            batch = ids[offset:offset + 500]
            rows = connection.execute(
                'SELECT m.id, m.created_ts, (r.read_ts IS NULL AND r.ack_ts IS NULL) '
                'FROM messages m JOIN message_recipients r ON r.message_id = m.id '
                'JOIN agents s ON s.id = m.sender_id '
                'WHERE m.project_id = ? AND r.agent_id = ? AND m.id IN ('
                + ','.join('?' for _ in batch) + ')', (project_id, agent_id, *batch)).fetchall()
            if len(rows) != len(batch) or {row[0] for row in rows} != set(batch):
                return None
            for _, created_ts, is_unread in rows:
                if previous < _mail_created_utc(created_ts) <= current and is_unread:
                    unread += 1
        return unread
    except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error):
        return None
    finally:
        connection.close()


if __name__ == '__main__':
    print(*unnotified_unread(sys.argv[1], sys.argv[2]))
