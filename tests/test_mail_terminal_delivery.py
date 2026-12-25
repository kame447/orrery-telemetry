"""Terminal delivery is its own value, never derived from read or ACK."""
import json
import sqlite3

import pytest

from dashboard import mail_signals, server
from test_dashboard_edge_message_identity import mail_database  # noqa: F401 (fixture)
from test_dashboard_topic_messages import _get

AT = 1766500000
PATH = "/api/mail/terminal-delivery"
KINDS = {"ExampleWorker": "claude-code", "ExampleReviewer": "codex", "ExampleGemini": "antigravity", "ExampleDsh": "dsh",
         "ExampleHermes": "hermes", "ChatRelay": "orrery-daemon", "ExampleApp": "codex-app", "ExampleDot": "orrery-dot",
         "ExampleMuse": "orrery-muse", "ExampleOther": "example-tool", "ExampleUnknown": ""}
UNKNOWN = {"state": "unknown", "ts_unix": None}


def row(result, source="watcher", **extra):
    success = {"last_success_epoch": AT} if result == "success" else {}
    return {"agent": "ExampleWorker", "msg_key": "100", "last_result": result, "source": source,
            "last_attempt_epoch": AT, **success, **extra}


@pytest.fixture
def mail_with_kinds(mail_database):  # noqa: F811
    """The Mail database also says what each agent is."""
    with sqlite3.connect(mail_database) as con:
        con.execute("ALTER TABLE agents ADD COLUMN program TEXT")
        con.execute("ALTER TABLE agents ADD COLUMN last_active_ts TEXT")
        con.executemany("INSERT INTO agents (project_id, name) SELECT 1, ? WHERE ? NOT IN (SELECT name FROM agents)",
                        [(name, name) for name in KINDS])
        con.executemany("UPDATE agents SET program = ? WHERE project_id = 1 AND name = ?",
                        [(program, name) for name, program in KINDS.items()])
    return mail_database


@pytest.mark.parametrize("entry,expected", [
    (row("success", "watcher-terminal"), {"state": "delivered", "ts_unix": AT}),
    (row("session_not_found", terminal=True), {"state": "no_session", "ts_unix": AT}),
    (row("submit_deferred", wait_reason="editor_not_empty"), {"state": "unconfirmed", "ts_unix": AT}),
    # Already read, a row from an older watcher, or a headless reply: not proof of typing.
    (row("success"), UNKNOWN),
    (row("success", "persistent-headless-replied"), UNKNOWN),
    (row("headless_reply_failed", "persistent-headless"), UNKNOWN),
    (row("below_min_importance"), UNKNOWN),
    (row("success", "watcher-terminal", last_success_epoch="soon"), UNKNOWN),
    (row(None), UNKNOWN),
    ("success", UNKNOWN),
    (None, UNKNOWN),
])
def test_one_record_becomes_one_value(entry, expected):
    assert mail_signals.terminal_delivery({"ExampleWorker:100": entry}, "ExampleWorker", 100, lambda _: True) == expected


def test_another_machines_recipient_is_unknown_even_with_a_local_row():
    state = {"ExampleWorker@node-b:100": row("session_not_found")}
    assert mail_signals.terminal_delivery(state, "ExampleWorker@node-b", 100, lambda _: True) == UNKNOWN


def test_a_missing_session_counts_only_for_agents_that_run_in_one(mail_with_kinds, tmp_path, monkeypatch):
    """The watcher records it for every recipient, also for one that reads its Mail without a terminal."""
    record = tmp_path / "notify-state.json"
    names = [*KINDS, "ExampleUnregistered"]
    record.write_text(json.dumps({f"{name}:{number}": row(result) for name in names
                                  for number, result in ((100, "session_not_found"), (101, "session_not_found"),
                                                         (102, "submit_deferred"))}))
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(record))
    in_terminal = {"ExampleWorker", "ExampleReviewer", "ExampleGemini", "ExampleDsh", "ExampleHermes"}
    for number, state in ((100, "no_session"), (102, "unconfirmed")):
        status, page = _get(server, PATH + "?" + "&".join(f"of={name}:{number}" for name in names))
        assert status == 200 and {found["recipient"]: found["state"] for found in page["deliveries"]} == {
            name: state if name in in_terminal else "unknown" for name in names}
    # 100 went to a Claude agent that has ended, 101 to a daemon.
    messages = server.edge_messages_payload("ChatRelay", "ExampleWorker")["messages"]
    assert {m["id"]: m["terminal_delivery"]["state"] for m in messages} == {100: "no_session", 101: "unknown"}


def test_edge_messages_report_delivery_without_touching_receipts(mail_database, tmp_path, monkeypatch):  # noqa: F811
    record = tmp_path / "notify-state.json"
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(record))

    def messages():
        return {m["id"]: m for m in server.edge_messages_payload("ChatRelay", "ExampleWorker")["messages"]}

    def receipts():
        with sqlite3.connect(mail_database) as con:
            return con.execute("SELECT * FROM message_recipients ORDER BY message_id").fetchall()

    before = receipts()
    assert {m["terminal_delivery"]["state"] for m in messages().values()} == {"unknown"}  # no file
    record.write_text("{")
    assert messages()[100]["terminal_delivery"] == UNKNOWN and messages()[100]["read_ts"]  # read, still unknown
    # 101 went to ChatRelay; a row for its sender says nothing about it.
    saved = json.dumps({"ChatRelay:101": row("success", "watcher-terminal"),
                        "ExampleWorker:101": row("session_not_found")})
    record.write_text(saved)
    reply = messages()[101]
    assert reply["terminal_delivery"] == {"state": "delivered", "ts_unix": AT}
    assert reply["read_ts"] is None and reply["ack_ts"] is None
    assert receipts() == before and record.read_text() == saved


def test_many_pairs_are_read_at_once_in_the_order_asked(mail_with_kinds, tmp_path, monkeypatch):
    record = tmp_path / "notify-state.json"
    record.write_text(json.dumps({"ExampleWorker:100": row("session_not_found"),
                                  "ChatRelay:101": row("success", "watcher-terminal")}))
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(record))
    status, page = _get(server, PATH + "?of=ChatRelay:101&of=ExampleWorker:100&of=ExampleWorker:101&of=ChatRelay@node-b:101")
    assert status == 200 and page == {"ok": True, "deliveries": [
        {"recipient": "ChatRelay", "id": 101, "state": "delivered", "ts_unix": AT},
        {"recipient": "ExampleWorker", "id": 100, "state": "no_session", "ts_unix": AT},
        {"recipient": "ExampleWorker", "id": 101, **UNKNOWN},
        {"recipient": "ChatRelay@node-b", "id": 101, **UNKNOWN},
    ]}
    for bad in ("", "?of=", "?of=ChatRelay", "?of=ChatRelay:x", "?of=:101", "?of=Chat%20Relay:101", "?of=ChatRelay:101&of=x"):
        assert _get(server, PATH + bad)[0] == 400
