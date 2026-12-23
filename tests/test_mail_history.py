"""The Mail history payloads read from a small database, without HTTP or tmux."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

import pytest

from dashboard import server

# History answers are reused for a minute per name and window, so each test asks for its own hours.
PROJECT = "/fixture/history"


def stamp(age):
    return datetime.fromtimestamp(time.time() - age, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


@pytest.fixture
def mail(tmp_path, monkeypatch):
    path = tmp_path / "mail.sqlite3"
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT,
                                 inception_ts TEXT, last_active_ts TEXT, retired_at TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                                   created_ts TEXT, subject TEXT, body_md TEXT, importance TEXT, thread_id TEXT);
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);
        """)
        con.executemany("INSERT INTO projects VALUES (?, ?)", [(1, PROJECT), (2, "/fixture/other")])
        con.executemany("INSERT INTO agents VALUES (?, ?, ?, 'codex', ?, ?, NULL)", [
            (1, 1, "Lead", stamp(9000), stamp(10)), (2, 1, "Worker", stamp(9000), stamp(10)),
            (3, 1, "Third", stamp(9000), stamp(10)), (4, 2, "Lead", stamp(9000), stamp(5)),
        ])

    def send(message_id, sender, recipients, age, subject="Note", body="body", project=1):
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, 'HIGH', 'thread')",
                        (message_id, project, sender, stamp(age), subject, body))
            con.executemany("INSERT INTO message_recipients VALUES (?, ?, 'to')",
                            [(message_id, agent) for agent in recipients])

    monkeypatch.setattr(server, "DB_PATH", str(path))
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_project_key", lambda: PROJECT)
    return send


def test_messages_since_keeps_the_newest_rows_in_order_and_never_reaches_past_five_minutes(mail):
    mail(1, 1, [2], 400, "Too old")
    mail(2, 1, [2], 200, "First")
    mail(3, 2, [1, 3], 100, "Second", "## Heading text\nrest")
    mail(4, 4, [4], 50, "Other project", project=2)
    mail(5, 1, [2], 20, "Last")
    payload = server.messages_since_payload(0)
    assert payload["ok"] and payload["since"] == payload["now"] - 300
    assert [(m["id"], m["sender"], m["recipient"]) for m in payload["messages"]][0] == (2, "Lead", "Worker")
    assert [m["id"] for m in payload["messages"]] == [2, 3, 3, 5]
    second = [m for m in payload["messages"] if m["id"] == 3]
    assert {m["recipient"] for m in second} == {"Lead", "Third"}
    assert second[0]["excerpt"] == "Heading text" and second[0]["importance"] == "high"
    assert [m["id"] for m in server.messages_since_payload(0, 1)["messages"]] == [5]
    assert server.messages_since_payload(payload["now"] - 60)["messages"][0]["id"] == 5


def test_history_shows_one_row_for_mail_between_two_selected_agents(mail):
    mail(1, 1, [2], 300, "Task A: build")
    mail(2, 2, [1], 200, "Re: done")
    mail(3, 3, [2], 100, "From outside")
    both = server.agent_history_payload(names=["Lead", "Worker"], hours=1)
    assert both["ok"] and both["names"] == ["Lead", "Worker"]
    assert [(e["id"], e["kind"], e["agent"]) for e in both["events"]] == [
        (1, "spawn", "Lead"), (2, "mail_sent", "Worker"), (3, "mail_recv", "Worker")]
    alone = server.agent_history_payload("Lead", hours=1)
    assert [(e["id"], e["kind"]) for e in alone["events"]] == [(1, "spawn"), (2, "mail_recv")]
    assert alone["initial_state"]["alive_agents"] == ["Lead"]


def test_history_shows_only_the_agents_own_mail_in_this_project(mail):
    mail(1, 1, [2], 300, "Own")
    mail(2, 2, [3], 200, "Between others")
    mail(3, 4, [4], 100, "Same name elsewhere", project=2)
    lead = server.agent_history_payload("Lead", hours=5)
    assert [e["subject"] for e in lead["events"]] == ["Own"]
    third = server.agent_history_payload("Third", hours=5)
    assert [(e["subject"], e["sender"], e["recipient"]) for e in third["events"]] == [
        ("Between others", "Worker", "Third")]


def test_history_thins_a_long_timeline_but_keeps_its_ends_and_task_starts(mail):
    for number in range(1, 261):
        mail(number, 1, [2], 3000 - number * 10, "Task B: start" if number == 100 else "Note")
    payload = server.agent_history_payload("Lead", hours=4)
    ids = [e["id"] for e in payload["events"]]
    assert payload["total_raw"] == 260 and len(ids) == 200
    assert ids == sorted(ids) and {1, 100, 260} <= set(ids)


def test_history_is_reused_within_its_lifetime_and_reports_bad_names(mail):
    mail(1, 1, [2], 100)
    first = server.agent_history_payload("Lead", hours=2)
    mail(2, 1, [2], 50)
    assert server.agent_history_payload("Lead", hours=2) is first
    assert len(server.agent_history_payload("Lead", hours=3)["events"]) == 2
    assert server.agent_history_payload("bad name") == {"ok": False, "error": "invalid agent name"}
    assert server.agent_history_payload("Missing") == {"ok": False, "error": "agent not found"}
