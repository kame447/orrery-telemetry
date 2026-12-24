"""Launches from a bound dot or Muse: off by default, one connection."""
from __future__ import annotations

from unittest import mock

import pytest

from orrery_chatgpt_mcp import dot_server, dot_tools
from orrery_chatgpt_mcp.dot_binding import load_binding, load_connection, write_binding_profile
from orrery_chatgpt_mcp.dot_server import DotGateway
from orrery_chatgpt_mcp.dot_spawn import SpawnSettings
from orrery_chatgpt_mcp.model import ToolError
from orrery_chatgpt_mcp.readonly_server import Config, ConfigurationError, pair
from dot_test_support import PROJECT, StubRuntime, connection_profile, private_dir

BOTH = pytest.mark.parametrize("program,prefix", [("orrery-dot", "ORRERY_DOT"), ("orrery-muse", "ORRERY_MUSE")])


def _env(prefix, **changes):
    values = {"ENABLE_SPAWN": "1", "SPAWN_DIRS": "work=/srv/work", "SPAWN_APPROVAL": "chat", **changes}
    return {f"{prefix}_{name}": value for name, value in values.items() if value is not None}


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
    {"ENABLE_SPAWN": "yes"},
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
def test_a_previewed_agent_starts_once(open_gateway, dashboard, program, prefix):
    gateway = open_gateway(program, SpawnSettings.from_env(_env(prefix)))
    tools = _tools(gateway)
    assert [name for name in tools if "spawn" in name] == [
        "orrery_spawn_status", "orrery_spawn_preview", "orrery_spawn_commit"]
    assert tools["orrery_spawn_preview"]["inputSchema"]["properties"]["directory"]["enum"] == ["work"]
    assert tools["orrery_spawn_commit"]["annotations"]["destructiveHint"] is True
    assert gateway.read_only is False

    preview = _preview(gateway)
    assert preview["launch"]["name"] == "CuriousNoether" and "/srv/work" not in str(preview)
    assert "approval" not in preview and dashboard.posts() == []

    first = _commit(gateway, preview, "launch-key-1")
    assert first["outcome"] == "accepted" and "/srv/work" not in str(first)
    assert _commit(gateway, preview, "launch-key-1")["replayed"] is True
    assert _commit(gateway, preview, "launch-key-2")["error"]["code"] == "preview_consumed"
    assert [(body["name"], body["dir"], body["task"]) for body in dashboard.posts()] == [
        ("CuriousNoether", "/srv/work", "Read the notes")]

    dashboard.spawn_status["CuriousNoether"] = {"ok": True, "name": "CuriousNoether", "state": "ready", "age": 1.0}
    assert _call(gateway, "orrery_spawn_status", {"name": "CuriousNoether"})["launch"]["state"] == "ready"


def test_an_unknown_outcome_is_named_and_never_sent_again(open_gateway, dashboard):
    gateway = open_gateway("orrery-dot", SpawnSettings.from_env(_env("ORRERY_DOT")))
    dashboard.spawn_mode = "drop"
    preview = _preview(gateway)
    answer = _commit(gateway, preview, "launch-key-1")
    assert answer["error"]["code"] == "outcome_unknown" and "CuriousNoether" in answer["error"]["message"]
    again = _commit(gateway, preview, "launch-key-1")
    assert again["outcome"] == "unknown" and again["reconciliation"]["state"] == "observed"
    assert len(dashboard.posts()) == 1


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
