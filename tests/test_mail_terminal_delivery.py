"""Terminal delivery is its own value, never derived from read or ACK."""
import json
import sqlite3

import pytest

from dashboard import mail_signals, server
from test_dashboard_edge_message_identity import mail_database  # noqa: F401 (fixture)
from test_dashboard_topic_messages import _get

AT = 1766500000
UNKNOWN = {"state": "unknown", "ts_unix": None}


def row(result, source="watcher", **extra):
    success = {"last_success_epoch": AT} if result == "success" else {}
    return {"agent": "ExampleWorker", "msg_key": "100", "last_result": result, "source": source,
            "last_attempt_epoch": AT, **success, **extra}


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
    assert mail_signals.terminal_delivery({"ExampleWorker:100": entry}, "ExampleWorker", 100) == expected


def test_another_machines_recipient_is_unknown_even_with_a_local_row():
    state = {"ExampleWorker@node-b:100": row("session_not_found")}
    assert mail_signals.terminal_delivery(state, "ExampleWorker@node-b", 100) == UNKNOWN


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


def test_many_pairs_are_read_at_once_in_the_order_asked(tmp_path, monkeypatch):
    record = tmp_path / "notify-state.json"
    record.write_text(json.dumps({"ExampleWorker:100": row("session_not_found"),
                                  "ChatRelay:101": row("success", "watcher-terminal")}))
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(record))
    path = "/api/mail/terminal-delivery"
    status, page = _get(server, path + "?of=ChatRelay:101&of=ExampleWorker:100&of=ExampleWorker:101&of=ChatRelay@node-b:101")
    assert status == 200 and page == {"ok": True, "deliveries": [
        {"recipient": "ChatRelay", "id": 101, "state": "delivered", "ts_unix": AT},
        {"recipient": "ExampleWorker", "id": 100, "state": "no_session", "ts_unix": AT},
        {"recipient": "ExampleWorker", "id": 101, **UNKNOWN},
        {"recipient": "ChatRelay@node-b", "id": 101, **UNKNOWN},
    ]}
    for bad in ("", "?of=", "?of=ChatRelay", "?of=ChatRelay:x", "?of=:101", "?of=Chat%20Relay:101", "?of=ChatRelay:101&of=x"):
        assert _get(server, path + bad)[0] == 400
