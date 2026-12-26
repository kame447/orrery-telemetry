"""Messages to existing agents: contract tests with a fake sender (no Mail process)."""
from __future__ import annotations

import contextlib
import json
import stat
import threading
from datetime import datetime

import pytest

import chatgpt_gateway_support  # noqa: F401  (puts the gateway source on sys.path)
from orrery_chatgpt_mcp import pairing
from orrery_chatgpt_mcp.auth import Principal
from orrery_chatgpt_mcp.config import APPROVAL_LOCAL, ConfigError, GatewayConfig, SCOPE_MESSAGE, SCOPE_READ
from orrery_chatgpt_mcp.dashboard import DashboardClient, DashboardError
from orrery_chatgpt_mcp.messaging import MessageTools, SenderError, unsafe_text
from orrery_chatgpt_mcp.server import Gateway
from orrery_chatgpt_mcp.tools import ToolError, ToolRegistry

ME = Principal("local-operator", frozenset({SCOPE_READ, SCOPE_MESSAGE}), None, 0)
INSTANCE = "8a4c1f43-6a43-4f2e-9a39-0f6c2b0a7d11"
WORKER = {"name": "ExampleWorker", "id": 7, "program": "claude-code", "project_id": 3, "registered_at": "2026-10-29T00:00:00", "retired": False}


class FakeSession:
    def __init__(self, sender):
        self.s = sender

    def identity(self):
        return dict(self.s.identity)

    def pin_running_peer(self, name, program):
        row = self.lookup(name)
        if row["program"] != program or row["retired"]:
            raise SenderError("daemon-peer-changed", sent=False)
        return row

    def lookup(self, name):
        if self.s.lookup_error:
            raise SenderError(self.s.lookup_error, sent=False)
        return dict(self.s.peers[name])

    def send(self, **kw):
        self.s.sent.append(kw)
        if self.s.send_error:
            code, sent = self.s.send_error
            raise SenderError(code, sent=sent)
        if self.s.receipt is not None:
            return self.s.receipt(kw)
        return receipt(self.s, kw)


def receipt(sender, kw, **payload):
    base = {"id": 100 + len(sender.sent), "from": sender.identity["name"], "to": [kw["to"]], "cc": [], "bcc": [],
            "thread_id": kw["thread_id"], "subject": kw["subject"], "body_md": kw["body_md"]}
    base.update(payload)
    return {"deliveries": [{"project": sender.identity["project_key"], "payload": base}], "count": 1}


class FakeSender:
    def __init__(self):
        self.identity = {"name": "ChatRelay", "agent_id": 9, "project_key": "/Users/x/proj", "instance": INSTANCE}
        self.peers = {"ExampleWorker": dict(WORKER)}
        self.pinned = {"ExampleWorker": 7}
        self.recipient_policy = "fixed"
        self.sent: list[dict] = []
        self.send_error = None
        self.lookup_error = None
        self.unavailable = None
        self.receipt = None

    def policy(self):
        return self.recipient_policy

    def allowed(self):
        if self.unavailable:
            raise SenderError(self.unavailable, sent=False)
        return dict(self.pinned)

    @contextlib.contextmanager
    def session(self):
        if self.unavailable:
            raise SenderError(self.unavailable, sent=False)
        yield FakeSession(self)


class StubDashboard:
    def __init__(self):
        self.rows: list[dict] = []
        self.roster: list[dict] = []
        self.down = False

    def agents(self):
        if self.down:
            raise DashboardError("down")
        return list(self.roster)

    def edge_messages(self, a, b, limit=200):
        if self.down:
            raise DashboardError("down")
        return list(self.rows)

    def terminal_delivery(self, message_id, recipient):
        return None


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    def make(**overrides):
        cfg = dict(state_dir=state, message_enabled=True, message_profile=tmp_path / "daemon.json", message_helper_root=tmp_path)
        cfg.update(overrides)
        config = GatewayConfig(pairing_secret="A" * 43, **cfg)
        return config

    sender, dash = FakeSender(), StubDashboard()

    def tools(config=None, clock=None):
        import time

        return MessageTools(config or make(), dash, clock=clock or time.time, sender=sender)

    return {"make": make, "tools": tools, "sender": sender, "dash": dash, "state": state}


def preview(t, **args):
    args.setdefault("recipient", "ExampleWorker")
    args.setdefault("instruction", "テストを追加してから PR を更新してください。")
    return t.preview(ME, args)


def commit(t, p, key="key-00000001", digest=None):
    return t.commit(ME, {"preview_id": p["preview_id"], "idempotency_key": key, "content_sha256": digest or p["content_sha256"]})


# -- off by default -------------------------------------------------------------

def test_messages_are_off_by_default_and_need_explicit_profile(tmp_path):
    base = dict(pairing_secret="A" * 43, state_dir=tmp_path)
    config = GatewayConfig(**base).validate()
    assert config.message_enabled is False
    with pytest.raises(ConfigError, match="ORRERY_MCP_MESSAGE_PROFILE"):
        GatewayConfig(**base, message_enabled=True, message_helper_root=tmp_path).validate()
    with pytest.raises(ConfigError, match="ambiguous"):
        GatewayConfig(**base, message_profile=tmp_path / "p.json").validate()
    with pytest.raises(ConfigError, match="chat or local"):
        GatewayConfig(**base, message_approval="none").validate()


def test_from_env_keeps_messages_off_without_the_switch(tmp_path):
    state = tmp_path / "state"
    pairing.create_secret(state)
    config = GatewayConfig.from_env({"ORRERY_MCP_STATE_DIR": str(state)})
    assert config.message_enabled is False and config.message_profile is None
    with pytest.raises(ConfigError, match="0 or 1"):
        GatewayConfig.from_env({"ORRERY_MCP_STATE_DIR": str(state), "ORRERY_MCP_ENABLE_MESSAGE": "yes"})


def test_registry_without_messages_has_no_message_tools(dashboard, tmp_path):
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    config = GatewayConfig(pairing_secret="A" * 43, state_dir=tmp_path, dashboard_url=dashboard.url)
    registry = ToolRegistry(config, DashboardClient(dashboard.url))
    names = {t["name"] for t in registry.definitions()}
    assert not any(n.startswith("orrery_message") for n in names)
    caps = registry.call(Principal("local-operator", frozenset({SCOPE_READ}), None, 0), "orrery_status", {})["capabilities"]
    assert caps["message_existing_agent"] is False and caps["message_recipients"] == []
    with pytest.raises(ToolError) as exc:
        registry.call(ME, "orrery_message_commit", {})
    assert exc.value.code == "unknown_tool"


def test_registry_with_messages_lists_tools_and_recipients(env, dashboard):
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    config = env["make"](dashboard_url=dashboard.url)
    registry = ToolRegistry(config, DashboardClient(dashboard.url), message_tools=env["tools"](config))
    defs = {t["name"]: t for t in registry.definitions()}
    assert {"orrery_message_preview", "orrery_message_commit", "orrery_message_status"} <= set(defs)
    assert defs["orrery_message_commit"]["annotations"]["destructiveHint"] is True
    status = defs["orrery_message_status"]
    assert status["annotations"] == {
        "readOnlyHint": False, "destructiveHint": False,
        "openWorldHint": False, "idempotentHint": True,
    }
    assert status["title"] == "Reconcile ORRERY message status"
    assert "local outcome ledger" in status["description"]
    assert "orrery_status" in defs["orrery_message_preview"]["description"]
    assert "expires_at_utc before asking for approval" in defs["orrery_message_preview"]["description"]
    assert "fresh approval" in defs["orrery_message_commit"]["description"]
    assert "ExampleWorker" not in defs["orrery_message_preview"]["description"]
    caps = registry.call(ME, "orrery_status", {})["capabilities"]
    assert caps["message_existing_agent"] is True and caps["message_recipients"] == ["ExampleWorker"]
    # Read scope alone cannot preview or send.
    with pytest.raises(ToolError) as exc:
        registry.call(Principal("x", frozenset({SCOPE_READ}), None, 0), "orrery_message_preview", {})
    assert exc.value.code == "insufficient_scope"


def test_recipient_discovery_tracks_profile_without_changing_tool_schema(env, dashboard):
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    config = env["make"](dashboard_url=dashboard.url)
    registry = ToolRegistry(config, DashboardClient(dashboard.url), message_tools=env["tools"](config))
    dashboard.agents = [
        {"name": "ExampleWorker", "category": "agent", "running": True},
        {"name": "NextWorker", "category": "agent", "running": True},
        {"name": "DisplayOnly", "category": "agent", "running": True, "display_only": True},
    ]
    schema = registry.definitions()
    caps = registry.call(ME, "orrery_status", {})["capabilities"]
    assert caps["message_recipient_profile"] == "configured"
    assert caps["message_recipient_count"] == 1
    assert caps["server_tool_names"] == sorted(t["name"] for t in schema)
    assert caps["scope_authorized_tool_names"] == caps["server_tool_names"]
    states = {a["name"]: a["message_recipient_state"]
              for a in registry.call(ME, "orrery_list_agents", {})["agents"]}
    assert states == {"ExampleWorker": "configured_unverified", "NextWorker": "not_configured"}

    env["sender"].pinned = {"NextWorker": 8}
    assert registry.definitions() == schema
    assert registry.call(ME, "orrery_status", {})["capabilities"]["message_recipients"] == ["NextWorker"]
    assert registry.call(ME, "orrery_get_agent", {"name": "NextWorker"})["agent"]["message_recipient_state"] == "configured_unverified"
    assert registry.call(ME, "orrery_get_agent", {"name": "ExampleWorker"})["agent"]["message_recipient_state"] == "not_configured"
    assert env["sender"].sent == []


def test_recipient_diagnostics_distinguish_scope_and_unreadable_profile(env, dashboard):
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    config = env["make"](dashboard_url=dashboard.url)
    registry = ToolRegistry(config, DashboardClient(dashboard.url), message_tools=env["tools"](config))
    read_only = Principal("read-only", frozenset({SCOPE_READ}), None, 0)
    caps = registry.call(read_only, "orrery_status", {})["capabilities"]
    assert caps["message_recipient_profile"] == "scope_missing"
    assert caps["message_recipients"] == []
    assert caps["message_recipient_count"] is None
    assert "orrery_message_commit" in caps["server_tool_names"]
    assert "orrery_message_commit" not in caps["scope_authorized_tool_names"]
    assert all(a["message_recipient_state"] == "scope_missing"
               for a in registry.call(read_only, "orrery_list_agents", {})["agents"])

    env["sender"].unavailable = "profile-unreadable"
    caps = registry.call(ME, "orrery_status", {})["capabilities"]
    assert caps["message_recipient_profile"] == "profile_unavailable"
    assert caps["message_recipient_count"] is None
    assert all(a["message_recipient_state"] == "profile_unavailable"
               for a in registry.call(ME, "orrery_list_agents", {})["agents"])
    assert env["sender"].sent == []


# -- preview -----------------------------------------------------------------------

def test_preview_shows_exact_message_and_sends_nothing(env):
    now = 1_700_000_000.5
    t = env["tools"](clock=lambda: now)
    p = preview(t, subject="追加指示")
    msg = p["message"]
    assert msg["to"] == {"name": "ExampleWorker", "mail_id": 7, "program": "claude-code", "project_id": 3}
    assert msg["from"] == {"name": "ChatRelay", "mail_id": 9}
    assert msg["mail_instance"] == INSTANCE and msg["project"] == "proj"
    assert msg["subject"] == "[ChatGPT] 追加指示"
    assert msg["body"].startswith("テストを追加してから PR を更新してください。\n\n---\n")
    assert "orrery-mcp-ref:" in msg["body"] and len(p["content_sha256"]) == 64
    assert p["expires_in_seconds"] == 600
    assert p["expires_at_utc"] == "2023-11-14T22:23:20.500000+00:00"
    assert datetime.fromisoformat(p["expires_at_utc"]).timestamp() == now + 600
    assert "expires_at_utc to the user before asking for approval" in p["next"]
    assert env["sender"].sent == []


@pytest.mark.parametrize("text", [
    "ok‮evil", "ok⁦x⁩", "zero​width", "bom﻿", "c1\x85", "bell\x07", "tag\U000e0041",
    "line sep", "private", "nul\x00",
])
def test_hidden_or_control_characters_are_refused(env, text):
    with pytest.raises(ToolError) as exc:
        preview(env["tools"](), instruction=text)
    assert exc.value.code == "invalid_arguments"
    assert env["sender"].sent == []


def test_subject_must_be_one_visible_line(env):
    for subject in ("two\nlines", "tab\there", "x" * 121, " "):
        with pytest.raises(ToolError):
            preview(env["tools"](), subject=subject)
    assert not unsafe_text("改行\nとタブ\tは本文なら可", multiline=True)


def test_unlisted_recipient_and_unexpected_arguments_are_refused(env):
    t = env["tools"]()
    with pytest.raises(ToolError) as exc:
        preview(t, recipient="SomeoneElse")
    assert exc.value.code == "recipient_not_allowed" and exc.value.data["allowed"] == ["ExampleWorker"]
    with pytest.raises(ToolError) as exc:
        preview(t, cc=["Other"])
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(ToolError):
        preview(t, recipient="Bad-Name")


@pytest.mark.parametrize("change", ["id", "retired", "missing"])
def test_preview_refuses_a_recipient_whose_identity_changed(env, change):
    s = env["sender"]
    if change == "id":
        s.peers["ExampleWorker"]["id"] = 8  # name recycled to a new Mail row
    elif change == "retired":
        s.peers["ExampleWorker"]["retired"] = True
    else:
        s.lookup_error = "daemon-peer-missing"
    with pytest.raises(ToolError) as exc:
        preview(env["tools"]())
    assert exc.value.code == "recipient_changed"


def test_unusable_sender_fails_closed(env):
    env["sender"].unavailable = "daemon-binding-mismatch"
    with pytest.raises(ToolError) as exc:
        preview(env["tools"]())
    assert exc.value.code == "sender_unavailable" and exc.value.data["reason"] == "daemon-binding-mismatch"


# -- commit / idempotency ----------------------------------------------------------

def test_commit_sends_once_and_replays(env):
    now = 1_700_000_000
    t = env["tools"](clock=lambda: now)
    p = preview(t)
    now += 599
    out = commit(t, p)
    assert out["outcome"] == "accepted" and out["message"]["mail_message_id"] == 101
    sent = env["sender"].sent
    assert len(sent) == 1 and sent[0]["to"] == "ExampleWorker" and sent[0]["body_md"] == p["message"]["body"]
    now += 1  # the durable replay still works after the preview expires
    again = commit(t, p)
    assert again["replayed"] is True and again["outcome"] == "accepted"
    assert len(sent) == 1


def test_commit_needs_the_preview_digest(env):
    t = env["tools"]()
    p = preview(t)
    with pytest.raises(ToolError) as exc:
        commit(t, p, digest="0" * 64)
    assert exc.value.code == "content_mismatch"
    assert env["sender"].sent == []
    assert commit(t, p)["outcome"] == "accepted"  # the real digest still works once


def test_key_reuse_for_another_message_and_preview_reuse_are_refused(env):
    t = env["tools"]()
    p1, p2 = preview(t), preview(t, instruction="別の指示")
    commit(t, p1)
    with pytest.raises(ToolError) as exc:
        commit(t, p2)
    assert exc.value.code == "idempotency_conflict"
    with pytest.raises(ToolError) as exc:
        commit(t, p1, key="key-00000002")
    assert exc.value.code == "preview_consumed"
    assert len(env["sender"].sent) == 1


@pytest.mark.parametrize("field,value", [("id", 8), ("program", "codex"), ("project_id", 4), ("retired", True),
                                         ("registered_at", "2026-10-30T00:00:00")])
def test_recipient_change_after_preview_is_not_sent(env, field, value):
    t = env["tools"]()
    p = preview(t)
    env["sender"].peers["ExampleWorker"][field] = value
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "recipient_changed"
    assert env["sender"].sent == []
    status = t.status(ME, {"idempotency_key": "key-00000001"})
    assert status["message"]["state"] == "rejected" and status["message"]["reason"] == "recipient-changed"


def test_sender_change_after_preview_is_not_sent(env):
    t = env["tools"]()
    p = preview(t)
    env["sender"].identity["instance"] = "00000000-0000-4000-8000-000000000000"
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "not_sent" and env["sender"].sent == []


def test_pre_send_daemon_refusal_is_reported_as_not_sent(env):
    t = env["tools"]()
    p = preview(t)
    env["sender"].send_error = ("daemon-peer-changed", False)
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "recipient_changed"
    assert t.status(ME, {"idempotency_key": "key-00000001"})["message"]["state"] == "rejected"


def test_unknown_outcome_is_never_resent_and_reconciles_from_mail(env):
    t = env["tools"]()
    p = preview(t)
    env["sender"].send_error = ("daemon-operation-failed", None)
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "outcome_unknown"
    assert exc.value.data["outcome"] == "unknown"
    assert "original idempotency_key" in exc.value.message
    assert "or create a replacement preview while delivery is uncertain" in exc.value.message
    assert len(env["sender"].sent) == 1
    env["sender"].send_error = None
    # Not visible in Mail yet: still unknown, and a repeated commit does not send again.
    again = commit(t, p)
    assert again["outcome"] == "unknown" and again["observation"]["mail_record"] == "not_found"
    assert "orrery_message_status" in again["next"]
    assert "replacement preview" in again["next"]
    env["dash"].down = True
    assert t.status(ME, {"idempotency_key": "key-00000001"})["observation"]["mail_record"] == "unavailable"
    env["dash"].down = False
    body = p["message"]["body"]
    thread = env["sender"].sent[0]["thread_id"]
    env["dash"].rows = [
        {"id": 55, "sender": "Imposter", "recipient": "ExampleWorker", "thread_id": thread, "body": body},
        # A later message that quotes the reference is not this message.
        {"id": 57, "sender": "ChatRelay", "recipient": "ExampleWorker", "thread_id": "other", "body": "quoted:\n" + body},
        {"id": 58, "sender": "ChatRelay", "recipient": "ExampleWorker", "thread_id": thread, "body": body + " edited"},
        {"id": 56, "sender": "ChatRelay", "recipient": "ExampleWorker", "thread_id": thread, "body": body, "read_ts": "t", "ack_ts": None,
         "subject": p["message"]["subject"]},
    ]
    # Exact copy, but the dashboard cannot say which Mail instance holds it: not promoted.
    status = t.status(ME, {"idempotency_key": "key-00000001"})
    assert status["message"]["state"] == "unknown"
    assert status["observation"]["mail_record"] == "copy_seen_identity_unverified"
    ident = {"mail_instance_id": INSTANCE, "sender_agent_id": 9, "recipient_agent_id": 7}
    env["dash"].rows = [{**r, **ident} for r in env["dash"].rows[:3]] + [
        {**env["dash"].rows[3], **ident, "mail_instance_id": "00000000-0000-4000-8000-000000000000"},  # restored clone
        {**env["dash"].rows[3], **ident, "subject": "changed"},
        {**env["dash"].rows[3], **ident, "subject": p["message"]["subject"]},
    ]
    status = t.status(ME, {"idempotency_key": "key-00000001"})
    assert status["message"]["state"] == "accepted" and status["message"]["reconciled"] is True
    assert status["message"]["mail_message_id"] == 56
    assert status["observation"]["mail_record"] == "found"
    assert (status["observation"]["read"], status["observation"]["acknowledged"]) == (True, False)
    assert "not observable" in status["note"]
    assert commit(t, p)["outcome"] == "accepted"
    assert len(env["sender"].sent) == 1


def _delivery(state, at=1766500000, name="ExampleWorker"):
    return 200, {"ok": True, "deliveries": {"101": {name: {"state": state, "ts_unix": at}}}}


@pytest.mark.parametrize("answer,expected", [
    (_delivery("shown"), {"state": "shown", "ts_unix": 1766500000}),
    (_delivery("no_session"), {"state": "no_session", "ts_unix": 1766500000}),
    (_delivery("shown", name="OtherWorker"), {"state": "unknown", "ts_unix": None}),
    (_delivery("read"), {"state": "unknown", "ts_unix": None}),
    (_delivery("shown", at=None), {"state": "unknown", "ts_unix": None}),
    ((200, {"ok": True, "deliveries": {"101": {}}}), {"state": "unknown", "ts_unix": None}),
    ((400, {"ok": False, "error": "of required"}), {"state": "unknown", "ts_unix": None}),  # an older dashboard
    ((404, None), {"state": "unknown", "ts_unix": None}),
])
def test_status_keeps_terminal_delivery_apart_from_read_and_ack(env, monkeypatch, answer, expected):
    t = env["tools"]()
    commit(t, preview(t))
    sent = env["sender"].sent[0]
    env["dash"].rows = [{
        "id": 101, "sender": "ChatRelay", "recipient": "ExampleWorker", "thread_id": sent["thread_id"],
        "body": sent["body_md"], "subject": sent["subject"], "read_ts": None, "ack_ts": None,
        "mail_instance_id": INSTANCE, "sender_agent_id": 9, "recipient_agent_id": 7,
    }]
    client, asked = DashboardClient("http://127.0.0.1:8770"), []
    monkeypatch.setattr(client, "_request", lambda *request: asked.append(request) or answer)
    env["dash"].terminal_delivery = client.terminal_delivery
    seen = t.status(ME, {"idempotency_key": "key-00000001"})["observation"]
    assert asked == [("GET", "/api/mail/terminal-delivery", {"ids": "101"})]
    assert seen["terminal_delivery"] == expected
    assert (seen["read"], seen["acknowledged"]) == (False, False)


def test_status_reports_read_and_ack_by_message_id(env):
    t = env["tools"]()
    p = preview(t)
    commit(t, p)
    sent = env["sender"].sent[0]
    row = {"id": 101, "sender": "ChatRelay", "recipient": "ExampleWorker", "thread_id": sent["thread_id"], "body": sent["body_md"],
           "subject": sent["subject"], "read_ts": "t", "ack_ts": "t2"}
    # Same names and message ID but other content (another Mail instance behind the dashboard): not trusted.
    env["dash"].rows = [{**row, "body": "other", "thread_id": "x"}]
    assert t.status(ME, {"idempotency_key": "key-00000001"})["observation"]["mail_record"] == "not_found"
    env["dash"].rows = [row]
    out = t.status(ME, {"idempotency_key": "key-00000001"})
    assert out["observation"]["mail_record"] == "copy_seen_identity_unverified"
    assert out["observation"]["read_unverified"] is True
    assert out["observation"]["terminal_delivery_unverified"] == {"state": "unknown", "ts_unix": None}
    ident = {"mail_instance_id": INSTANCE, "sender_agent_id": 9, "recipient_agent_id": 7}
    # Without subject evidence there is no exact match, even with the right identities.
    env["dash"].rows = [{k: v for k, v in {**row, **ident}.items() if k != "subject"}]
    assert t.status(ME, {"idempotency_key": "key-00000001"})["observation"]["mail_record"] == "not_found"
    env["dash"].rows = [{**row, **ident}]
    out = t.status(ME, {"idempotency_key": "key-00000001"})
    assert out["observation"]["mail_record"] == "found"
    assert (out["observation"]["read"], out["observation"]["acknowledged"]) == (True, True)
    # No record of the notice: unknown, even though the Mail was read.
    assert out["observation"]["terminal_delivery"] == {"state": "unknown", "ts_unix": None}
    with pytest.raises(ToolError) as exc:
        t.status(ME, {"idempotency_key": "never-used-key"})
    assert exc.value.code == "not_found"
    # Another connection subject cannot read this record.
    with pytest.raises(ToolError):
        t.status(Principal("other", ME.scopes, None, 0), {"idempotency_key": "key-00000001"})


def test_hourly_cap_counts_durable_records(env):
    config = env["make"](message_max_per_hour=2)
    t = env["tools"](config)
    for i in range(2):
        commit(t, preview(t), key=f"key-cap-{i:04d}")
    with pytest.raises(ToolError) as exc:
        commit(t, preview(t), key="key-cap-9999")
    assert exc.value.code == "rate_limited"
    assert len(env["sender"].sent) == 2


def test_ledger_survives_restart_but_previews_do_not(env):
    t1 = env["tools"]()
    p = preview(t1)
    commit(t1, p)
    t2 = env["tools"]()  # a new process with the same state dir
    assert commit(t2, p)["replayed"] is True
    p2 = preview(t1, instruction="second")
    with pytest.raises(ToolError) as exc:
        commit(t2, p2, key="key-00000002")
    assert exc.value.code == "preview_not_found"
    assert exc.value.data == {"outcome": "not_sent"}
    assert "ask for fresh approval" in exc.value.message
    assert len(env["sender"].sent) == 1


def test_unavailable_preview_has_the_same_mcp_result_for_every_cause(env):
    now = 1_700_000_000
    config = env["make"]()
    tools = env["tools"](config, clock=lambda: now)
    gateway = Gateway(config, dashboard=env["dash"])
    gateway.tools = ToolRegistry(config, env["dash"], message_tools=tools)
    p = preview(tools)
    args = {"preview_id": p["preview_id"], "content_sha256": p["content_sha256"], "idempotency_key": "key-00000001"}

    def call(principal, arguments):
        status, reply = gateway.handle_rpc(principal, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "orrery_message_commit", "arguments": arguments},
        })
        assert status == 200
        return reply["result"]

    missing = call(ME, {**args, "preview_id": "missing-preview-00000000"})
    other = Principal("other-operator", ME.scopes, None, 0)
    assert call(other, args) == missing

    # A new gateway on the same state directory loses the live preview.
    restarted = env["tools"](config, clock=lambda: now)
    gateway.tools = ToolRegistry(config, env["dash"], message_tools=restarted)
    assert call(ME, args) == missing

    now += 600
    gateway.tools = ToolRegistry(config, env["dash"], message_tools=tools)
    assert call(ME, args) == missing
    assert call(other, args) == missing
    assert missing["isError"] is True
    error = missing["structuredContent"]["error"]
    assert error["code"] == "preview_not_found" and error["outcome"] == "not_sent"
    assert "This commit did not send anything" in error["message"]
    assert "orrery_message_status" in error["message"] and "original idempotency_key" in error["message"]
    assert "orrery_message_preview" in error["message"] and "ask for fresh approval" in error["message"]
    assert json.loads(missing["content"][0]["text"]) == missing["structuredContent"]
    assert env["sender"].sent == []


def test_repreview_after_expiry_requires_a_new_local_approval(env):
    now = 1_700_000_000
    config = env["make"](message_approval=APPROVAL_LOCAL)
    t = env["tools"](config, clock=lambda: now)
    old = preview(t)
    previous_code = old["approval"]["code"]
    pairing.approve(env["state"], previous_code, now=now)
    now += 600
    with pytest.raises(ToolError) as expired:
        commit(t, old)
    assert expired.value.code == "preview_not_found"
    fresh = preview(t)
    assert fresh["preview_id"] != old["preview_id"]
    assert fresh["content_sha256"] != old["content_sha256"]
    assert fresh["message"]["to"] == old["message"]["to"]
    assert fresh["message"]["subject"] == old["message"]["subject"]
    with pytest.raises(ToolError) as digest:
        commit(t, fresh, key="key-00000002", digest=old["content_sha256"])
    assert digest.value.code == "content_mismatch"
    with pytest.raises(ToolError) as approval:
        commit(t, fresh, key="key-00000002")
    assert approval.value.code == "approval_required"
    assert env["sender"].sent == []
    pairing.approve(env["state"], fresh["approval"]["code"], now=now)
    assert commit(t, fresh, key="key-00000002")["outcome"] == "accepted"
    assert len(env["sender"].sent) == 1
    assert env["sender"].sent[0]["body_md"] == fresh["message"]["body"]


def test_racing_commits_with_one_key_send_once(env):
    t = env["tools"]()
    p = preview(t)
    results, errors = [], []

    def go():
        try:
            results.append(commit(t, p))
        except ToolError as exc:
            errors.append(exc.code)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(env["sender"].sent) == 1
    assert len(results) == 8 and not errors


def test_local_approval_mode_binds_the_exact_body(env):
    config = env["make"](message_approval=APPROVAL_LOCAL)
    t = env["tools"](config)
    p = preview(t)
    code = p["approval"]["code"]
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "approval_required" and env["sender"].sent == []
    record = pairing.read_pending(env["state"], code)
    assert record["summary"]["kind"] == "message" and record["summary"]["task"] == p["message"]["body"]
    pairing.approve(env["state"], code, shown=record)
    # An approval that does not cover this body is refused.
    approved = env["state"] / "approvals" / f"approved-{code}.json"
    good = approved.read_text()
    approved.write_text(json.dumps({**json.loads(good), "task_sha256": "0" * 64}))
    with pytest.raises(ToolError):
        commit(t, p)
    approved.write_text(good)
    assert commit(t, p)["outcome"] == "accepted"


def test_audit_and_ledger_hold_no_body_and_are_private(env):
    t = env["tools"]()
    p = preview(t, instruction="SECRET-BODY-TEXT do this")
    commit(t, p)
    for name in ("message-audit.jsonl", "message-ledger.json"):
        path = env["state"] / name
        assert "SECRET-BODY-TEXT" not in path.read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    events = [json.loads(line)["event"] for line in (env["state"] / "message-audit.jsonl").read_text().splitlines()]
    assert events == ["preview", "dispatch", "accepted"]


def test_cli_describes_a_pending_message_with_escapes(env):
    from orrery_chatgpt_mcp.server import _describe

    config = env["make"](message_approval=APPROVAL_LOCAL)
    p = preview(env["tools"](config))
    text = _describe(pairing.read_pending(env["state"], p["approval"]["code"]), full=True)
    assert "message to ExampleWorker (Mail ID 7) from ChatRelay" in text
    assert "<end of message>" in text and "テストを追加" in text


# -- regressions for the independent audit (REVIEW-astra.md F1–F8) --------------------

def test_f2_structured_mail_refusal_is_not_reported_as_accepted(env):
    t = env["tools"]()
    p = preview(t)
    env["sender"].receipt = lambda kw: {"error": {"type": "FILE_RESERVATION_CONFLICT", "message": "x", "conflicts": []}}
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "not_sent" and exc.value.data["reason"] == "mail-file-reservation-conflict"
    assert t.status(ME, {"idempotency_key": "key-00000001"})["message"]["state"] == "rejected"


@pytest.mark.parametrize("bad", [
    lambda s, kw: {"error": {"type": "SOMETHING_NEW"}},
    lambda s, kw: {"error": {"type": []}},
    lambda s, kw: {"error": {"type": {}}},
    lambda s, kw: {"deliveries": [], "count": 0},
    lambda s, kw: receipt(s, kw, id=None),
    lambda s, kw: receipt(s, kw, to=["Someone"]),
    lambda s, kw: receipt(s, kw, thread_id="other"),
    lambda s, kw: receipt(s, kw, subject="other"),
    lambda s, kw: {**receipt(s, kw), "count": 2},
    lambda s, kw: {"ok": True},
])
def test_f2_unrecognised_or_mismatched_receipt_is_unknown(env, bad):
    t = env["tools"]()
    p = preview(t)
    env["sender"].receipt = lambda kw: bad(env["sender"], kw)
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "outcome_unknown"
    env["sender"].receipt = None
    assert commit(t, p)["outcome"] == "unknown"  # replay, never a second send
    assert len(env["sender"].sent) == 1


def test_f2_a_changed_stored_body_is_not_ordinary_success(env):
    t = env["tools"]()
    p = preview(t)
    env["sender"].receipt = lambda kw: receipt(env["sender"], kw, body_md="rewritten")
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "delivered_with_changes"
    env["sender"].receipt = None
    again = commit(t, p)
    assert again["replayed"] is True and again["message"]["body_verified"] is False
    assert again["message"]["reason"] == "body-changed-by-mail"
    assert len(env["sender"].sent) == 1


def test_f3_image_references_and_importance_are_refused(env):
    t = env["tools"]()
    for text in ("see ![x](example.png)", "![](data:image/png;base64,AAAA)"):
        with pytest.raises(ToolError) as exc:
            preview(t, instruction=text)
        assert "image" in exc.value.message
    with pytest.raises(ToolError):
        preview(t, importance="high")
    assert preview(t, instruction="a [link](https://example.test) is fine")["message"]["importance"] == "normal"


def test_f5_a_key_is_never_reusable_even_after_a_week(env):
    now = [1_000_000.0]
    t = env["tools"](clock=lambda: now[0])
    first = preview(t)
    commit(t, first, key="key-forever-1")
    now[0] += 30 * 24 * 3600
    commit(t, preview(t, instruction="other"), key="key-forever-2")
    again = preview(t, instruction="third")
    with pytest.raises(ToolError) as exc:
        commit(t, again, key="key-forever-1")
    assert exc.value.code == "idempotency_conflict"
    assert len(env["sender"].sent) == 2


def test_f7_ledger_failure_after_send_never_invites_a_resend(env):
    t = env["tools"]()
    p = preview(t)
    real = t._ledger.update

    def failing(key, **fields):
        if fields.get("state") == "accepted":
            raise OSError("disk full")
        return real(key, **fields)

    t._ledger.update = failing
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "outcome_unrecorded" and exc.value.data["mail_message_id"] == 101
    t._ledger.update = real
    out = commit(t, p)  # the key is still taken: replay, no second send
    assert out["replayed"] is True and len(env["sender"].sent) == 1


def test_f7_unfinished_dispatch_is_reported_as_unknown(env):
    now = [1_000_000.0]
    t = env["tools"](clock=lambda: now[0])
    p = preview(t)
    real = t._ledger.update
    t._ledger.update = lambda key, **f: (_ for _ in ()).throw(OSError("disk full"))
    env["sender"].send_error = ("daemon-operation-failed", None)
    with pytest.raises(ToolError) as exc:
        commit(t, p)
    assert exc.value.code == "outcome_unknown"  # not masked by the failed record write
    t._ledger.update = real
    env["dash"].down = True
    status = t.status(ME, {"idempotency_key": "key-00000001"})
    assert status["message"]["state"] == "dispatching"  # still in its first two minutes
    now[0] += 600
    status = t.status(ME, {"idempotency_key": "key-00000001"})
    assert status["message"]["state"] == "unknown" and status["message"]["reason"] == "dispatch-unfinished"
    assert len(env["sender"].sent) == 1


# -- F1: the helper import trusts nothing writable by others ---------------------------------

_LOADER = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from orrery_chatgpt_mcp.messaging import SenderError, load_daemon_module
try:
    load_daemon_module(Path(sys.argv[2]))
    print("loaded")
except SenderError as exc:
    print(exc.code)
"""


def _fake_checkout(root):
    pkg = root / "integrations/codex_app/src/agentstack_codex_app"
    mail = root / "packages/agentstack_mail/src/agentstack_mail"
    pkg.mkdir(parents=True)
    mail.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    marker = root.parent / "executed"
    (pkg / "daemon_runtime.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    (mail / "__init__.py").write_text("")
    for path in [root, *root.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    return pkg, mail, marker


def _load(root):
    import subprocess
    import sys as _sys
    from chatgpt_gateway_support import SRC

    out = subprocess.run([_sys.executable, "-I", "-B", "-c", _LOADER, str(SRC), str(root)], capture_output=True, text=True, timeout=60)
    return out.stdout.strip() or out.stderr


@pytest.mark.parametrize("damage", ["none", "package_dir", "module_file", "symlink", "ancestor", "src_dir",
                                    "integrations", "codex_app", "packages", "agentstack_mail"])
def test_f1_unsafe_helper_code_is_refused_before_it_runs(tmp_path, damage):
    base = tmp_path / "base"
    base.mkdir(mode=0o755)
    root = base / "checkout"
    pkg, mail, marker = _fake_checkout(root)
    if damage == "package_dir":
        pkg.chmod(0o777)
    elif damage == "module_file":
        (pkg / "daemon_runtime.py").chmod(0o666)
    elif damage == "symlink":
        (mail / "linked.py").symlink_to(pkg / "__init__.py")
    elif damage == "ancestor":
        base.chmod(0o777)
    elif damage == "src_dir":
        pkg.parent.chmod(0o775)
    elif damage in ("integrations", "codex_app"):
        (root / "integrations" / ("codex_app" if damage == "codex_app" else "")).chmod(0o777)
    elif damage in ("packages", "agentstack_mail"):
        (root / "packages" / ("agentstack_mail" if damage == "agentstack_mail" else "")).chmod(0o777)
    result = _load(root)
    if damage == "none":
        assert result == "loaded" and marker.exists()
    else:
        assert result == "helper-root-unsafe", result
        assert not marker.exists()


def running_row(name="ExampleWorker", **changes):
    return {"name": name, "program": "claude-code", "category": "agent",
            "running": True, "mail_linked": True, **changes}


def running_tools(env):
    env["sender"].recipient_policy = "running_agents"
    env["sender"].pinned = {}
    env["dash"].roster = [running_row()]
    return env["tools"]()


@pytest.mark.parametrize(("tool", "arguments"), [
    ("orrery_list_agents", {}),
    ("orrery_get_agent", {"name": "ExampleWorker"}),
])
def test_running_recipient_views_use_one_roster_per_call(env, dashboard, tool, arguments):
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    env["sender"].recipient_policy = "running_agents"
    dashboard.agents = [
        running_row(),
        running_row("DuplicateWorker"),
        running_row("DuplicateWorker", display_only=True),
    ]
    config = env["make"](dashboard_url=dashboard.url)
    client = DashboardClient(dashboard.url)
    messages = MessageTools(config, client, clock=lambda: 0, sender=env["sender"])
    registry = ToolRegistry(config, client, message_tools=messages)

    for linked, expected in [(True, "configured_unverified"), (False, "not_configured")]:
        dashboard.agents[0]["mail_linked"] = linked
        dashboard.requests.clear()
        result = registry.call(ME, tool, arguments)
        rows = result["agents"] if tool == "orrery_list_agents" else [result["agent"]]
        states = {row["name"]: row["message_recipient_state"] for row in rows}
        assert states["ExampleWorker"] == expected
        if tool == "orrery_list_agents":
            assert states["DuplicateWorker"] == "not_configured"
        assert dashboard.requests == [("GET", "/api/agents", None)]
    assert not env["sender"].sent


def test_running_policy_admits_new_agents_without_editing_fixed_list(env):
    t = running_tools(env)
    for n in range(20):
        name = f"NewWorker{n}"
        env["dash"].roster.append(running_row(name))
        env["sender"].peers[name] = {**WORKER, "name": name, "id": 100 + n}
    assert len(t.recipients()) == 21
    p = preview(t, recipient="NewWorker19")
    assert p["message"]["to"]["mail_id"] == 119
    assert not env["sender"].sent
    assert commit(t, p)["outcome"] == "accepted"
    assert env["sender"].pinned == {}
    assert len(env["sender"].sent) == 1
    assert commit(t, p)["replayed"] is True
    assert len(env["sender"].sent) == 1


@pytest.mark.parametrize("changes", [
    {"running": False}, {"category": "finished"}, {"mail_linked": False},
    {"retired": True}, {"retired_but_alive": True}, {"display_only": True},
    {"program": "orrery-daemon"},
])
def test_running_policy_excludes_noneligible_agents(env, changes):
    t = running_tools(env)
    env["dash"].roster = [running_row(**changes)]
    assert t.recipients() == []
    with pytest.raises(ToolError) as exc:
        preview(t)
    assert exc.value.code == "recipient_not_allowed"
    assert not env["sender"].sent


@pytest.mark.parametrize("change", ["retired", "stopped", "new_id", "program", "outage", "duplicate", "revoked"])
def test_running_policy_rechecks_after_preview(env, change):
    t = running_tools(env)
    p = preview(t)
    if change == "retired":
        env["sender"].peers["ExampleWorker"]["retired"] = True
    elif change == "stopped":
        env["dash"].roster.clear()
    elif change == "new_id":
        env["sender"].peers["ExampleWorker"]["id"] += 1
    elif change == "program":
        env["dash"].roster[0]["program"] = "codex-cli"
    elif change == "outage":
        env["dash"].down = True
    elif change == "duplicate":
        env["dash"].roster.append(running_row(running=False))
    elif change == "revoked":
        env["sender"].recipient_policy = "fixed"
    with pytest.raises(ToolError):
        commit(t, p)
    assert not env["sender"].sent


def test_running_policy_catalog_stays_stable_and_status_tracks_roster(env):
    t = running_tools(env)
    before = t.definitions()
    env["dash"].roster = [running_row("AnotherAgent")]
    assert t.recipients() == ["AnotherAgent"]
    assert t.definitions() == before
    assert "AnotherAgent" not in json.dumps(before)


def test_running_policy_conflicts_with_spawn_only_registration(env):
    t = running_tools(env)
    cfg = env["make"](auto_register_spawned=True)
    t = env["tools"](cfg)
    assert t.recipient_policy() == "unavailable"
    with pytest.raises(ToolError):
        preview(t)
    assert not env["sender"].sent


def test_an_unreachable_dashboard_hides_the_list_and_preview_says_why(env, dashboard):
    from orrery_chatgpt_mcp.dashboard import DashboardError

    t = running_tools(env)

    def unreachable():
        raise DashboardError("fixture")

    t._dashboard.agents = unreachable
    assert t.recipient_snapshot() is None
    with pytest.raises(ToolError) as exc:
        preview(t)
    assert exc.value.data == {"reason": "dashboard-unavailable"}
    assert env["sender"].sent == []


def test_unavailable_policy_is_unreadable_not_empty_or_configured(env, dashboard):
    """running_agents + auto_register_spawned: the policy is 'unavailable'.

    The status snapshot must say the profile is unreadable (not a configured
    empty list, and not any allowlist), no names are offered, and a preview
    stops on recipient-policy-unavailable even for a live, pinned agent.
    """
    from orrery_chatgpt_mcp.dashboard import DashboardClient

    running_tools(env)
    env["sender"].pinned = {"ExampleWorker": 7}      # a list that must never be returned
    cfg = env["make"](dashboard_url=dashboard.url, auto_register_spawned=True)
    t = env["tools"](cfg)
    assert t.recipient_policy() == "unavailable"
    assert t.recipient_snapshot() is None
    assert t.recipients() == []
    registry = ToolRegistry(cfg, DashboardClient(dashboard.url), message_tools=t)
    caps = registry.call(ME, "orrery_status", {})["capabilities"]
    assert caps["message_recipient_profile"] == "profile_unavailable"
    assert caps["message_recipients"] == []
    assert caps["message_recipient_count"] is None
    assert all(a["message_recipient_state"] == "profile_unavailable"
               for a in registry.call(ME, "orrery_list_agents", {})["agents"])
    with pytest.raises(ToolError) as exc:
        preview(t)
    assert exc.value.code == "sender_unavailable"
    assert exc.value.data == {"reason": "recipient-policy-unavailable"}
    assert env["sender"].sent == []


@pytest.mark.parametrize("binding", [
    {"mail_agent_id": 8, "mail_instance_id": INSTANCE},
    {"mail_agent_id": 7, "mail_instance_id": "different"},
    {"project_key": "/other/project"},
])
def test_running_policy_refuses_conflicting_roster_binding(env, binding):
    t = running_tools(env)
    env["dash"].roster = [running_row(**binding)]
    with pytest.raises(ToolError) as exc:
        preview(t)
    assert exc.value.code == "recipient_changed"
    assert not env["sender"].sent


def test_running_policy_accepts_instance_binding_and_rechecks_it(env):
    t = running_tools(env)
    env["dash"].roster = [running_row(mail_agent_id=7, mail_instance_id=INSTANCE)]
    p = preview(t)
    env["dash"].roster[0]["mail_agent_id"] = 8
    with pytest.raises(ToolError):
        commit(t, p)
    assert not env["sender"].sent


def test_running_policy_excludes_unobserved_instance_and_includes_codex_app(env):
    t = running_tools(env)
    env["dash"].roster = [running_row(mail_agent_id=None, mail_instance_id=INSTANCE)]
    assert not t.recipients()
    env["dash"].roster = [running_row(mail_linked=False, surface="codex-app")]
    assert t.recipients() == ["ExampleWorker"]
