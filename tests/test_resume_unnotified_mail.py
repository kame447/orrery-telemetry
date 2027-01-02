"""A resumed Claude is told how many withdrawn notices are still unread (#476)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from claude_resume_harness import mail
from test_claude_resume_mail import NAME, resume
from test_claude_terminal_resume_mail import session_start

UNREAD = "停止中に届いて通知されなかった未読"
UNKNOWN = "確認できませんでした。fetch_inbox"


def _mail_db(path, receipts):
    with sqlite3.connect(path) as connection:
        connection.executescript(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY);"
            "CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER,"
            " read_ts TEXT, ack_ts TEXT);")
        connection.execute("INSERT INTO agents VALUES (1, ?)", (NAME,))
        for message_id, (read_ts, ack_ts) in receipts.items():
            connection.execute("INSERT INTO messages VALUES (?)", (message_id,))
            connection.execute("INSERT INTO message_recipients VALUES (?, 1, ?, ?)",
                               (message_id, read_ts, ack_ts))
    return path


def _notify_state(runtime, rows):
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "notify-state.json"
    path.write_text(json.dumps({f"{agent}:{key}": {"agent": agent, "msg_key": str(key), "last_result": result}
                                for agent, key, result in rows}), encoding="utf-8")
    return path


def _start(resume, tmp_path, db, source="resume"):
    runtime, registration = resume[0], resume[1]
    return session_start(runtime, registration, tmp_path, source=source,
                         extra={"AGENTSTACK_MAIL_DB": str(db)}).stdout


ABSENT = "session_not_found"
STAMP = "2026-12-23T00:00:00+00:00"


def test_resume_counts_only_unread_notices_withdrawn_for_this_agent(resume, mail, tmp_path):
    db = _mail_db(tmp_path / "mail.sqlite3", {
        9001: (None, None), 9002: (None, None), 9003: (STAMP, None), 9004: (None, STAMP),
        9005: (None, None), 9006: (None, None)})
    state = _notify_state(resume[0], [
        (NAME, 9001, ABSENT), (NAME, 9002, ABSENT), (NAME, 9003, ABSENT), (NAME, 9004, ABSENT),
        (NAME, 9005, "success"), ("OtherFixture", 9006, ABSENT)])
    before = (state.read_bytes(), db.read_bytes())
    for _ in range(2):  # reporting marks nothing, so it repeats until read
        out = _start(resume, tmp_path, db)
        assert f"{UNREAD}が、少なくとも 2 件あります" in out
        assert UNKNOWN not in out and "900" not in out
    assert (state.read_bytes(), db.read_bytes()) == before


@pytest.mark.parametrize("source", ["startup", "compact", "clear"])
def test_other_session_starts_say_nothing(resume, mail, tmp_path, source):
    db = _mail_db(tmp_path / "mail.sqlite3", {9001: (None, None)})
    _notify_state(resume[0], [(NAME, 9001, ABSENT)])
    out = _start(resume, tmp_path, db, source=source)
    assert "already registered" in out and UNREAD not in out and UNKNOWN not in out


@pytest.mark.parametrize("rows", [None, [], [(NAME, 9001, ABSENT)]], ids=["no-record", "empty", "all-read"])
def test_resume_with_nothing_unread_says_nothing(resume, mail, tmp_path, rows):
    db = _mail_db(tmp_path / "mail.sqlite3", {9001: (STAMP, None)})
    if rows is not None:
        _notify_state(resume[0], rows)
    out = _start(resume, tmp_path, db)
    assert "already registered" in out and UNREAD not in out and UNKNOWN not in out


@pytest.mark.parametrize("case", ["no-database", "broken-record", "key-without-message-id"])
def test_resume_does_not_claim_none_when_it_cannot_tell(resume, mail, tmp_path, case):
    db = tmp_path / "mail.sqlite3"
    if case != "no-database":
        _mail_db(db, {})
    state = _notify_state(resume[0], [(NAME, "mtime-1-2" if case == "key-without-message-id" else 9001, ABSENT)])
    if case == "broken-record":
        state.write_text("{broken", encoding="utf-8")
    out = _start(resume, tmp_path, db)
    assert UNKNOWN in out and UNREAD not in out


def test_resume_keeps_the_known_count_when_a_notice_id_exceeds_sqlite_range(resume, mail, tmp_path):
    db = _mail_db(tmp_path / "mail.sqlite3", {9001: (None, None)})
    state = _notify_state(resume[0], [
        (NAME, str(1 << 63), ABSENT), (NAME, 9001, ABSENT)])
    before = (state.read_bytes(), db.read_bytes())
    out = _start(resume, tmp_path, db)
    assert f"{UNREAD}が、少なくとも 1 件あります" in out
    assert UNKNOWN not in out
    assert (state.read_bytes(), db.read_bytes()) == before
