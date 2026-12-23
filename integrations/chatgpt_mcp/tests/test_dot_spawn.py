"""Launches from a bound dot or Muse: off by default, one connection, capped and announced."""
from __future__ import annotations

import time
from unittest import mock

import pytest

from orrery_chatgpt_mcp import dot_server, dot_spawn, dot_tools
from orrery_chatgpt_mcp.dot_binding import load_binding, load_connection, write_binding_profile
from orrery_chatgpt_mcp.dot_server import DotGateway
from orrery_chatgpt_mcp.dot_spawn import SpawnSettings
from orrery_chatgpt_mcp.model import ToolError
from orrery_chatgpt_mcp.readonly_server import Config, ConfigurationError, pair
from dot_test_support import PROJECT, StubRuntime, connection_profile, private_dir

REAL_NOTIFY = dot_spawn._notify
BOTH = pytest.mark.parametrize("program,prefix", [("orrery-dot", "ORRERY_DOT"), ("orrery-muse", "ORRERY_MUSE")])


def _env(prefix, **changes):
    values = {"ENABLE_SPAWN": "1", "SPAWN_DIRS": "work=/srv/work", "SPAWN_APPROVAL": "chat", **changes}
    return {f"{prefix}_{name}": value for name, value in values.items() if value is not None}


@pytest.fixture(autouse=True)
def notices(monkeypatch):
    shown = []
    monkeypatch.setattr(dot_spawn, "_notify", lambda title, body: shown.append((title, body)))
    return shown


@pytest.fixture
def open_gateway(tmp_path, dashboard, monkeypatch):
    opened = []

    def make(program, settings):
        root = private_dir(tmp_path / "root")
        connection_profile(root)
        profile = root / "binding.json"
        write_binding_profile(profile, name="Commander", agent_id=7, project_key=PROJECT, program=program,
                              connection=str(root / "connection.json"), lock_path=str(root / "binding.lock"))
        monkeypatch.setenv("ORRERY_DOT_BINDING_PATH", str(profile))
        runtime = StubRuntime(load_binding(profile), load_connection(root / "connection.json"))
        opened.append(runtime)
        config = Config("legacy", dashboard.url, 8792, private_dir(tmp_path / "state"), PROJECT)
        with mock.patch.object(dot_tools.DotRuntime, "open", classmethod(lambda cls, path, **kwargs: runtime)):
            gateway = DotGateway(config, spawn=settings, events_enabled=False)
        opened.append(gateway)
        return gateway

    make.opened = opened
    yield make
    for item in opened:
        if isinstance(item, DotGateway):
            item.close()


def _tools(gateway):
    _, answer = gateway.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return {tool["name"]: tool for tool in answer["result"]["tools"]}


def _call(gateway, name, args):
    _, answer = gateway.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": name, "arguments": args}})
    return answer["result"]["structuredContent"]


def test_launching_is_off_by_default_and_chatgpt_settings_do_not_enable_it():
    assert SpawnSettings.from_env({}) is None
    assert SpawnSettings.from_env(_env("ORRERY_DOT", ENABLE_SPAWN="0")) is None
    assert SpawnSettings.from_env(_env("ORRERY_MCP")) is None


@BOTH
@pytest.mark.parametrize("changes", [
    {"SPAWN_APPROVAL": None}, {"SPAWN_APPROVAL": "local"}, {"SPAWN_APPROVAL": "Chat"},
    {"SPAWN_DIRS": None}, {"SPAWN_DIRS": "work"}, {"SPAWN_DIRS": "work=relative"}, {"SPAWN_DIRS": "Bad Name=/srv"},
    {"ENABLE_SPAWN": "yes"}, {"SPAWN_MAX_PER_HOUR": "0"}, {"SPAWN_MAX_PER_HOUR": "21"}, {"SPAWN_MAX_PER_HOUR": "many"},
])
def test_an_incomplete_or_unknown_setting_is_refused(program, prefix, changes):
    with pytest.raises(ConfigurationError, match=prefix):
        SpawnSettings.from_env(_env(prefix, **changes))


def test_only_the_bound_connection_can_be_enabled(open_gateway):
    with pytest.raises(ConfigurationError):
        SpawnSettings.from_env({**_env("ORRERY_DOT"), **_env("ORRERY_MUSE")})
    with pytest.raises(ConfigurationError, match="ORRERY_MUSE_ENABLE_SPAWN"):
        open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_MUSE")))
    assert open_gateway.opened[0].closed


def test_launching_needs_a_binding(tmp_path, dashboard, monkeypatch):
    monkeypatch.delenv("ORRERY_DOT_BINDING_PATH", raising=False)
    config = Config("legacy", dashboard.url, 8792, private_dir(tmp_path / "state"), PROJECT)
    with pytest.raises(ToolError, match="binding"):
        DotGateway(config, spawn=SpawnSettings.from_env(_env("ORRERY_DOT")), events_enabled=False)


@BOTH
def test_no_launch_tool_without_the_setting(open_gateway, program, prefix):
    gateway = open_gateway(program, None)
    assert not [name for name in _tools(gateway) if "spawn" in name]
    assert _call(gateway, "orrery_spawn_preview", {"task": "t", "directory": "work"})["error"]["code"] == "unknown_tool"


def _preview(gateway, task="Read the notes"):
    return _call(gateway, "orrery_spawn_preview", {"task": task, "directory": "work"})


def _commit(gateway, preview, key):
    return _call(gateway, "orrery_spawn_commit", {"preview_id": preview["preview_id"], "idempotency_key": key})


@BOTH
def test_a_previewed_agent_starts_once_and_is_announced_without_its_task(open_gateway, dashboard, notices, program, prefix):
    gateway = open_gateway(program, SpawnSettings.from_env(_env(prefix)))
    tools = _tools(gateway)
    assert [name for name in tools if "spawn" in name] == [
        "orrery_spawn_status", "orrery_spawn_preview", "orrery_spawn_commit"]
    assert tools["orrery_spawn_preview"]["inputSchema"]["properties"]["directory"]["enum"] == ["work"]
    assert tools["orrery_spawn_commit"]["annotations"]["destructiveHint"] is True
    assert gateway.read_only is False

    preview = _preview(gateway)
    assert preview["launch"]["name"] == "CuriousNoether" and "/srv/work" not in str(preview)
    assert "approval" not in preview and dashboard.posts() == [] and notices == []

    first = _commit(gateway, preview, "launch-key-1")
    assert first["outcome"] == "accepted" and "/srv/work" not in str(first)
    assert _commit(gateway, preview, "launch-key-1")["replayed"] is True
    assert _commit(gateway, preview, "launch-key-2")["error"]["code"] == "preview_consumed"
    assert [(body["name"], body["dir"], body["task"]) for body in dashboard.posts()] == [
        ("CuriousNoether", "/srv/work", "Read the notes")]
    label = {"orrery-dot": "Dots", "orrery-muse": "Muse"}[program]
    assert notices == [(f"ORRERY launch from {label}", "CuriousNoether is starting in work (claude-opus-5-5)")]

    dashboard.spawn_status["CuriousNoether"] = {"ok": True, "name": "CuriousNoether", "state": "ready", "age": 1.0}
    assert _call(gateway, "orrery_spawn_status", {"name": "CuriousNoether"})["launch"]["state"] == "ready"


def test_an_unknown_outcome_is_announced_named_and_never_sent_again(open_gateway, dashboard, notices):
    gateway = open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_DOT")))
    dashboard.spawn_mode = "drop"
    preview = _preview(gateway)
    answer = _commit(gateway, preview, "launch-key-1")
    assert answer["error"]["code"] == "outcome_unknown" and "CuriousNoether" in answer["error"]["message"]
    again = _commit(gateway, preview, "launch-key-1")
    assert again["outcome"] == "unknown" and again["reconciliation"]["state"] == "observed"
    assert len(dashboard.posts()) == 1
    assert [body for _, body in notices] == ["CuriousNoether may have started in work (claude-opus-5-5)"]


def test_the_hourly_cap_counts_unknown_outcomes_but_not_refused_ones(open_gateway, dashboard, notices):
    gateway = open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_DOT", SPAWN_MAX_PER_HOUR="2")))
    now = [time.time()]
    flow = gateway.provider.spawn._registry._spawn
    flow._clock = lambda: now[0]

    def launch(number, mode="ok"):
        dashboard.spawn_mode = mode
        dashboard.names_taken.discard("CuriousNoether")
        preview = _preview(gateway)
        return preview, _commit(gateway, preview, f"launch-key-{number}")

    assert launch(1, "fail")[1]["error"]["code"] == "spawn_failed"
    assert launch(2, "drop")[1]["error"]["code"] == "outcome_unknown"
    assert launch(3)[1]["outcome"] == "accepted"
    sent = len(dashboard.posts())
    preview, refused = launch(4)
    assert refused["error"]["code"] == "rate_limited"
    assert len(dashboard.posts()) == sent and len(notices) == 2

    assert _commit(gateway, preview, "launch-key-4")["error"]["code"] == "rate_limited"
    now[0] += 3600
    assert launch(5)[1]["outcome"] == "accepted"


@BOTH
def test_a_failure_whose_cleanup_is_unconfirmed_counts_and_is_announced_once(open_gateway, dashboard, notices, program, prefix):
    gateway = open_gateway(program, SpawnSettings.from_env(_env(prefix, SPAWN_MAX_PER_HOUR="1")))
    first, second = _preview(gateway), _preview(gateway)
    dashboard.spawn_hook = lambda body: (400, {"ok": False, "child_name": body["name"], "cleanup_incomplete": True,
                                               "cleanup_state": "unknown", "error": "cleanup is unconfirmed"})
    assert _commit(gateway, first, "launch-key-1")["error"]["code"] == "spawn_failed"
    assert _commit(gateway, first, "launch-key-1")["outcome"] == "rejected"
    assert [body for _, body in notices] == ["CuriousNoether may have started in work (claude-opus-5-5)"]
    dashboard.spawn_hook = None
    assert _commit(gateway, second, "launch-key-2")["error"]["code"] == "rate_limited"
    assert len(dashboard.posts()) == 1


def test_the_default_cap_is_five_and_chatgpt_has_neither_cap_nor_notice(tmp_path, dashboard):
    from orrery_chatgpt_mcp.config import GatewayConfig
    from orrery_chatgpt_mcp.dashboard import DashboardClient
    from orrery_chatgpt_mcp.tools import ToolRegistry

    assert SpawnSettings.from_env(_env("ORRERY_DOT")).max_per_hour == 5
    flow = ToolRegistry(GatewayConfig(), DashboardClient(dashboard.url))._spawn
    assert flow._hourly_limit is None and flow._on_launch is None


@pytest.mark.parametrize("failure", [OSError("missing"), dot_spawn.subprocess.TimeoutExpired("osascript", 3)])
def test_a_failed_notice_does_not_break_the_launch(open_gateway, dashboard, monkeypatch, failure):
    monkeypatch.setattr(dot_spawn, "_notify", REAL_NOTIFY)
    monkeypatch.setattr(dot_spawn.sys, "platform", "darwin")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        raise failure

    monkeypatch.setattr(dot_spawn.subprocess, "run", run)
    gateway = open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_DOT")))
    assert _commit(gateway, _preview(gateway, "Secret task text"), "launch-key-1")["outcome"] == "accepted"
    assert commands[0][0] == "/usr/bin/osascript"
    assert commands[0][-2:] == ["ORRERY launch from Dots", "CuriousNoether is starting in work (claude-opus-5-5)"]
    assert "Secret task text" not in str(commands)


def test_a_directory_outside_the_list_is_refused_before_the_dashboard(open_gateway, dashboard):
    gateway = open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_DOT")))
    answer = _call(gateway, "orrery_spawn_preview", {"task": "t", "directory": "/srv/other"})
    assert answer["error"]["code"] == "invalid_arguments"
    assert dashboard.posts(real_only=False) == []


def test_serve_reads_the_setting_and_stops_when_it_is_incomplete(tmp_path, monkeypatch, capsys):
    state = private_dir(tmp_path / "state")
    pair(Config("legacy", "http://127.0.0.1:1", 8792, state, PROJECT))
    for name, value in {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_PROJECT_KEY": PROJECT,
                        "ORRERY_MCP_STATE_DIR": str(state), "ORRERY_DOT_ENABLE_SPAWN": "1"}.items():
        monkeypatch.setenv(name, value)
    assert dot_server.main(["serve"]) == 2
    assert "ORRERY_DOT_SPAWN_APPROVAL=chat" in capsys.readouterr().err
