"""Explicit personal Brave, isolated fallback and fail-closed host diagnostics."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import chrome_readiness, server
from dashboard.agent_card import tool_permissions
from hooks import child_tools


@pytest.fixture
def mac_brave(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(child_tools, "_MAC_APPLICATIONS", tmp_path / "system")
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "not_installed"})
    executable = tmp_path / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
    executable.parent.mkdir(parents=True)
    executable.touch()
    executable.chmod(0o700)
    return executable


def test_isolated_fallback_never_opens_personal_profile(mac_brave):
    _, definition = child_tools._browser_mcp("temporary")
    args = definition["args"]
    assert "--isolated" in args
    assert args[args.index("--executablePath") + 1] == str(mac_brave)
    assert not {"--autoConnect", "--userDataDir", "--browserUrl", "--wsEndpoint"} & set(args)
    chrome = mac_brave.parents[3] / "Google Chrome.app/Contents/MacOS/Google Chrome"
    chrome.parent.mkdir(parents=True)
    chrome.touch()
    chrome.chmod(0o700)
    assert "--executablePath" not in child_tools._browser_mcp("temporary")[1]["args"]


def test_personal_brave_pins_the_profile_and_mcp(mac_brave, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "brave"})
    assert child_tools.parse_cli(["browser-mode:brave"]) == spec["tools"]
    name, definition = child_tools._browser_mcp("brave")
    assert name == "chrome-devtools"
    assert definition["args"] == [
        "-y", "chrome-devtools-mcp@1.10.1", "--autoConnect",
        "--userDataDir", str(tmp_path / child_tools.BRAVE_DATA_DIR), "--no-usage-statistics",
    ]
    assert child_tools.table_entry(definition)[:2] == ("chrome-devtools-mcp", "1.10.1")
    assert "--userDataDir" not in child_tools._browser_mcp("personal")[1]["args"]
    assert "brave" in child_tools.launch_browser_modes({})["codex"]
    assert tool_permissions(spec, {})[1] is True


def test_brave_plans_share_the_managed_transport(mac_brave, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "brave"})
    settings = tmp_path / "claude.json"
    settings.write_text("{}")
    name, definition = child_tools._browser_mcp("brave")
    claude = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=False, claude_json=str(settings))
    assert claude["servers"][name] == definition
    assert "--no-chrome" in claude["flags"]
    with pytest.raises(child_tools.ToolsError, match="cannot be combined"):
        child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=True, claude_json=str(settings))
    codex = {}
    child_tools.codex_apply(codex, spec)
    assert codex["mcp_servers"][name]["args"] == definition["args"]
    assert codex["mcp_servers"][name]["enabled_tools"]
    native = child_tools.native_plan(spec, cwd=str(tmp_path), claude_json=str(settings))
    assert native["servers"][name] == definition
    assert native["browser_mode"] == "brave"
    agy = child_tools.agy_config("/fixture/mail", spec, runtime=str(tmp_path),
                                 project="fixture", child="FixtureAgent", mail_env="")
    assert agy["mcpServers"][name] == definition


@pytest.mark.parametrize(("marker", "state", "blocked"), [
    (None, None, True),
    ("12345\n/not-devtools\n", None, True),
    ("12345\n/devtools/browser/fixture\n", "approval", False),
    ("12345\n/devtools/browser/fixture\n", "ready", False),
    ("12345\n/devtools/browser/fixture\n", "reply_timeout", True),
])
def test_brave_readiness_uses_only_brave_marker(monkeypatch, tmp_path, marker, state, blocked):
    monkeypatch.setattr(chrome_readiness.Path, "home", lambda: tmp_path)
    def run(args, **kwargs):
        assert args[-1] == "Brave Browser"
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(chrome_readiness.subprocess, "run", run)
    path = tmp_path / child_tools.BRAVE_DATA_DIR / "DevToolsActivePort"
    if marker:
        path.parent.mkdir(parents=True)
        path.write_text(marker)
    calls = []
    def probe(port, endpoint):
        calls.append((port, endpoint))
        return state
    monkeypatch.setattr(chrome_readiness, "_devtools_state", probe)
    reason, unavailable = chrome_readiness.brave_browser_reason()
    assert unavailable is blocked
    assert bool(calls) is (state is not None)
    if state == "approval":
        assert reason == chrome_readiness.BRAVE_APPROVAL_REASON
    if state == "ready":
        assert not reason


def test_brave_not_supported_on_non_mac(monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    with pytest.raises(child_tools.ToolsError, match="My Brave requires"):
        child_tools._browser_mcp("brave")


def test_spawn_rejects_unready_brave_before_dispatch(monkeypatch):
    tools = server._child_tools_module()
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(tools, "_browser_mcp", lambda mode: ("chrome-devtools", {}))
    payload = {"tools": {"browser_mode": "brave"}}
    monkeypatch.setattr(chrome_readiness, "brave_browser_reason", lambda: ("Enable Brave debugging", True))
    assert server._spawn_tools_args(payload, "codex", False, "") == ((), "Enable Brave debugging")
    monkeypatch.setattr(chrome_readiness, "brave_browser_reason",
                        lambda: (chrome_readiness.BRAVE_APPROVAL_REASON, False))
    args, error = server._spawn_tools_args(payload, "codex", False, "")
    assert error is None and "browser-mode:brave" in args


def test_permission_card_brave_display_cache_does_not_authorize_launch(monkeypatch):
    tools = server._child_tools_module()
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(tools, "native_codex_config", lambda **kw: {})
    monkeypatch.setattr(tools, "launch_browser_modes",
                        lambda config, **kw: {"codex": ["off", "temporary", "brave"]})
    monkeypatch.setattr(tools, "_browser_mcp", lambda mode: ("chrome-devtools", {}))
    results = iter([("", False), ("Enable Brave debugging", True)])
    calls = []
    def probe():
        calls.append(1)
        return next(results)
    monkeypatch.setattr(chrome_readiness, "brave_browser_reason", probe)
    server._reset_personal_browser_cache()
    try:
        assert "brave" in server._permission_browser_catalog()[0]["codex"]
        assert "brave" in server._permission_browser_catalog()[0]["codex"]
        assert len(calls) == 1
        assert server._spawn_tools_args({"tools": {"browser_mode": "brave"}}, "codex", False, "") == ((), "Enable Brave debugging")
        modes, unavailable, _ = server._permission_browser_catalog()
        assert "brave" not in modes["codex"]
        assert unavailable["brave"]["reason"] == "Enable Brave debugging"
        assert len(calls) == 2
    finally:
        server._reset_personal_browser_cache()


def test_temporary_browser_prompt_preserves_isolation_with_brave_fallback(mac_brave):
    spec = child_tools.normalize(tools={"browser_mode": "temporary"})
    for provider in ("claude", "codex", "dsh", "hermes", "antigravity"):
        prompt = child_tools.prompt_text(spec, provider)
        assert "Temporary browser (isolated Chrome or Brave)" in prompt
        assert "registered chrome-devtools MCP" in prompt
        assert "Do not switch to a personal browser profile" in prompt
        assert "My Brave" not in prompt
