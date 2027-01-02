"""The receipt lookup must read only one row, never message content."""
from datetime import datetime, timezone
import json
import runpy
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
mail_read_state = runpy.run_path(str(ROOT / 'bin/lib/mail_read_state.py'))
read_state = mail_read_state['read_state']
unnotified_unread = mail_read_state['unnotified_unread']
period_count = mail_read_state['unnotified_unread_between']


def _database(path, *, read_ts=None, ack_ts=None):
    with sqlite3.connect(path) as connection:
        connection.executescript(
            'CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT);'
            'CREATE TABLE messages (id INTEGER PRIMARY KEY);'
            'CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER,'
            ' read_ts TEXT, ack_ts TEXT);'
        )
        connection.execute("INSERT INTO agents VALUES (1, 'Reader')")
        connection.execute('INSERT INTO messages VALUES (7)')
        connection.execute('INSERT INTO message_recipients VALUES (7, 1, ?, ?)',
                           (read_ts, ack_ts))
    return path


def test_an_unread_receipt_is_distinct_from_a_read_one(tmp_path):
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state('Reader', 7, database=path) == 'unread'
    assert read_state('Reader', 7, database=tmp_path / 'missing.sqlite3') is None


@pytest.mark.parametrize('column', ['read_ts', 'ack_ts'])
def test_read_and_acknowledged_receipts_both_mean_delivered(tmp_path, column):
    stamp = '2026-11-30T00:00:00+00:00'
    path = _database(tmp_path / 'mail.sqlite3', **{column: stamp})
    assert read_state('Reader', 7, database=path) == 'read'


@pytest.mark.parametrize('agent,message_id', [('Other', 7), ('Reader', 8), ('Reader', 'x'), ('Reader', True), ('', 7)])
def test_an_unknown_pair_is_not_guessed(tmp_path, agent, message_id):
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state(agent, message_id, database=path) is None


def test_the_lookup_does_not_require_a_body_column(tmp_path):
    # The fixture schema has no messages.body_md: a receipt read must not
    # select content and must still work against this minimal shape.
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state('Reader', 7, database=path) == 'unread'

@pytest.mark.parametrize('both_recipients', [False, True])
@pytest.mark.parametrize('first_read', [False, True])
def test_duplicate_names_across_projects_are_unknown(tmp_path, both_recipients, first_read):
    stamp = '2026-11-30T00:00:00+00:00'
    path = _database(tmp_path / 'mail.sqlite3', read_ts=stamp if first_read else None)
    with sqlite3.connect(path) as connection:
        connection.execute('ALTER TABLE agents ADD COLUMN project_id INTEGER NOT NULL DEFAULT 1')
        connection.execute('CREATE UNIQUE INDEX uq_agent_project_name ON agents(project_id, name)')
        connection.execute("INSERT INTO agents (id, name, project_id) VALUES (2, 'Reader', 2)")
        if both_recipients:
            connection.execute('INSERT INTO message_recipients VALUES (7, 2, ?, NULL)',
                               (None if first_read else stamp,))
    assert read_state('Reader', 7, database=path) is None


PRIOR_OPEN = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
CURRENT_OPEN = datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)
ABSENT = 'session_not_found'


def _period_fixture(tmp_path, retired_at=None):
    db, state = tmp_path / 'period.sqlite3', tmp_path / 'notify-state.json'
    rows = [
        # msg, created (legacy SQLite UTC and explicit offset), receipt owner, read, ack
        (7, '2026-12-22 23:59:59.999999', 1, None, None),
        (8, '2026-12-23 00:00:00', 1, None, None),
        (9, '2026-12-23 00:00:00.000001', 1, None, None),
        (10, '2026-12-23T02:00:00+01:00', 1, None, None),
        (11, '2026-12-23 01:00:00.000001', 1, None, None),
        (12, '2026-12-23 00:10:00', 1, None, None),
        (13, '2026-12-23 00:10:00', 1, '2026-12-23T00:20:00Z', None),
        (14, '2026-12-23 00:10:00', 1, None, '2026-12-23T00:20:00Z'),
        (15, '2026-12-23 00:10:00', 2, None, None),
        (16, '2026-12-23 00:10:00', 1, None, None),
        (17, '2026-12-23 00:10:00', 1, None, None),
    ]
    with sqlite3.connect(db) as connection:
        connection.executescript(
            'CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);'
            'CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, retired_at TEXT);'
            'CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER, created_ts TEXT);'
            'CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER,'
            ' read_ts TEXT, ack_ts TEXT, PRIMARY KEY(message_id, agent_id));'
            "INSERT INTO mail_instances VALUES (1, 'fixture-instance');"
            "INSERT INTO agents VALUES (2, 2, 'Other', NULL);")
        connection.execute("INSERT INTO agents VALUES (1, 1, 'Reader', ?)", (retired_at,))
        for mid, created, owner, read, ack in rows:
            connection.execute('INSERT INTO messages VALUES (?, ?, ?, ?)',
                               (mid, 2 if mid == 15 else 1, owner, created))
            connection.execute('INSERT INTO message_recipients VALUES (?, ?, ?, ?)',
                               (mid, owner, read, ack))
    entries = {}
    for mid, *_ in rows:
        name = 'Other' if mid == 15 else 'Reader'
        entries[f'{name}:{mid}'] = {
            'agent': name, 'msg_key': str(mid),
            'last_result': 'success' if mid == 12 else ABSENT,
            # A withdrawal after the opening cutoff is not a new Mail arrival.
            'last_attempt_ts': '2026-12-23T01:10:00Z',
            'source': 'watcher-terminal' if mid == 17 else 'watcher',
        }
    state.write_text(json.dumps(entries), encoding='utf-8')
    return db, state


def _period_count(db, state, **changes):
    args = dict(database=db, instance_id='fixture-instance', agent_id=1,
                project_id=1, previous_open=PRIOR_OPEN, current_open=CURRENT_OPEN)
    args.update(changes)
    return period_count('Reader', state, **args)


@pytest.mark.parametrize('retired_at', [None, '2026-12-23T00:30:00Z'])
def test_period_uses_mail_arrival_not_withdrawal_or_retirement(tmp_path, retired_at):
    db, state = _period_fixture(tmp_path, retired_at)
    before = db.read_bytes(), state.read_bytes()
    # 9 after prior, 10 exact current, 16 same-project recipient, 17 terminal-source.
    # The helper classifies last_result, not whether any text actually appeared.
    assert _period_count(db, state) == 4
    # A later window cannot repeat those 4; only 11 arrived after the opening.
    assert _period_count(db, state, previous_open=CURRENT_OPEN,
                         current_open=CURRENT_OPEN.replace(hour=2)) == 1
    # Existing caller with no window or new schema args is unchanged.
    assert unnotified_unread('Reader', state, database=db) == (7, 0)
    assert (db.read_bytes(), state.read_bytes()) == before


@pytest.mark.parametrize('changes', [
    {'instance_id': 'different-instance'}, {'agent_id': 2}, {'project_id': 2},
    {'agent_id': True}, {'agent_id': 2**63}, {'previous_open': None},
    {'previous_open': PRIOR_OPEN.replace(tzinfo=None)}, {'current_open': CURRENT_OPEN.replace(tzinfo=None)},
    {'previous_open': CURRENT_OPEN}, {'previous_open': CURRENT_OPEN.replace(hour=2)},
])
def test_period_rejects_unknown_owner_or_clock(tmp_path, changes):
    db, state = _period_fixture(tmp_path)
    before = db.read_bytes(), state.read_bytes()
    assert _period_count(db, state, **changes) is None
    assert (db.read_bytes(), state.read_bytes()) == before


@pytest.mark.parametrize('case', [
    'duplicate-name', 'wrong-recipient', 'missing-message', 'foreign-project', 'missing-sender',
    'bad-created', 'date-only',
    'broken-state', 'missing-state', 'missing-db', 'fallback-key', 'boolean-key',
    'overflow-key', 'noncanonical-key', 'mismatched-key', 'wrong-name', 'missing-result',
])
def test_period_does_not_report_partial_counts_when_unknown(tmp_path, case):
    db, state = _period_fixture(tmp_path)
    if case == 'duplicate-name':
        with sqlite3.connect(db) as connection:
            connection.execute("INSERT INTO agents VALUES (3, 3, 'Reader', NULL)")
    elif case == 'wrong-recipient':
        with sqlite3.connect(db) as connection:
            connection.execute('UPDATE message_recipients SET agent_id = 2 WHERE message_id = 9')
    elif case == 'missing-message':
        with sqlite3.connect(db) as connection:
            connection.execute('DELETE FROM messages WHERE id = 9')
    elif case == 'foreign-project':
        with sqlite3.connect(db) as connection:
            connection.execute('UPDATE messages SET project_id = 2 WHERE id = 9')
    elif case == 'missing-sender':
        with sqlite3.connect(db) as connection:
            connection.execute('UPDATE messages SET sender_id = 99 WHERE id = 9')
    elif case in ('bad-created', 'date-only'):
        with sqlite3.connect(db) as connection:
            connection.execute('UPDATE messages SET created_ts = ? WHERE id = 9',
                               ('not-a-time' if case == 'bad-created' else '2026-12-23',))
    elif case == 'broken-state':
        state.write_text('{broken', encoding='utf-8')
    elif case == 'missing-state':
        state = tmp_path / 'no-state.json'
    elif case == 'missing-db':
        db = tmp_path / 'no-db.sqlite3'
    elif case in ('wrong-name', 'missing-result'):
        entries = json.loads(state.read_text(encoding='utf-8'))
        if case == 'wrong-name':
            entries['Reader:9']['agent'] = 'Other'
        else:
            del entries['Reader:9']['last_result']
        state.write_text(json.dumps(entries), encoding='utf-8')
    else:
        entries = json.loads(state.read_text(encoding='utf-8'))
        entries['Reader:9']['msg_key'] = {
            'fallback-key': 'mtime-1-2', 'boolean-key': True,
            'overflow-key': str(2**63), 'noncanonical-key': '09',
            'mismatched-key': '10',
        }[case]
        state.write_text(json.dumps(entries), encoding='utf-8')
    before = tuple(p.read_bytes() if p.exists() else None for p in (db, state))
    assert _period_count(db, state) is None
    assert tuple(p.read_bytes() if p.exists() else None for p in (db, state)) == before


def test_period_valid_empty_record_is_zero(tmp_path):
    db, state = _period_fixture(tmp_path)
    state.write_text('{}', encoding='utf-8')
    before = db.read_bytes(), state.read_bytes()
    assert _period_count(db, state) == 0
    assert (db.read_bytes(), state.read_bytes()) == before


@pytest.mark.parametrize('fault', [None, 'foreign-project', 'missing-sender',
                                   'wrong-recipient', 'missing-recipient'])
def test_period_validates_all_chunks_before_reporting(tmp_path, fault):
    db, state = _period_fixture(tmp_path)
    ids = list(range(1000, 1501))  # 501 eligible IDs, one after the current 500-ID chunk.
    last = ids[-1]
    with sqlite3.connect(db) as connection:
        connection.executemany(
            'INSERT INTO messages (id, project_id, sender_id, created_ts) VALUES (?, 1, 1, ?)',
            [(mid, '2026-12-23 00:10:00') for mid in ids])
        connection.executemany(
            'INSERT INTO message_recipients VALUES (?, 1, NULL, NULL)',
            [(mid,) for mid in ids])
        # Corrupt only the later chunk. The first 500 remain eligible.
        if fault == 'foreign-project':
            connection.execute('UPDATE messages SET project_id = 2 WHERE id = ?', (last,))
        elif fault == 'missing-sender':
            connection.execute('UPDATE messages SET sender_id = 99 WHERE id = ?', (last,))
        elif fault == 'wrong-recipient':
            connection.execute('UPDATE message_recipients SET agent_id = 2 WHERE message_id = ?', (last,))
        elif fault == 'missing-recipient':
            connection.execute('DELETE FROM message_recipients WHERE message_id = ?', (last,))
    # Reverse insertion order: batch selection must not depend on JSON order.
    state.write_text(json.dumps({
        f'Reader:{mid}': {'agent': 'Reader', 'msg_key': str(mid), 'last_result': ABSENT}
        for mid in reversed(ids)
    }), encoding='utf-8')
    before = db.read_bytes(), state.read_bytes()
    # A corrupt later chunk is unknown, not a partial count of 500 or zero.
    assert _period_count(db, state) == (501 if fault is None else None)
    assert (db.read_bytes(), state.read_bytes()) == before
