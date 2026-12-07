"""Optional Gemini Web setup must preserve unrelated MCP settings."""
import importlib.util
import json
from pathlib import Path
import tomllib

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "integrations/gemini_web/manage.py"
if not SOURCE.exists():
    SOURCE = Path(__file__).with_name("manage.py")
SPEC = importlib.util.spec_from_file_location("gemini_web_setup", SOURCE)
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


def test_claude_addition_preserves_existing_permissions_and_secrets():
    original = {"mcpServers": {"orrery-mail": {"url": "http://localhost:18765/mcp",
                  "headers": {"Authorization": "Bearer do-not-print"}}},
                "projects": {"/work": {"allowedTools": ["Read"]}},
                "permissions": {"deny": ["Bash(rm:*)"]}}
    encoded = json.dumps(original).encode()
    result = json.loads(setup.plan_claude(encoded, "/tmp/path with spaces/run.sh"))
    entry = result["mcpServers"].pop("gemini-web")
    assert result == original
    assert entry == {"type": "stdio", "command": "/tmp/path with spaces/run.sh", "args": []}
    assert encoded == json.dumps(original).encode()


def test_codex_addition_preserves_table_semantics_comments_and_approvals():
    original = b'# Keep this comment\napproval_policy = "on-request"\n[mcp_servers.orrery-mail]\nurl = "http://localhost:18765/mcp"\n[mcp_servers.orrery-mail.http_headers]\nAuthorization = "Bearer private"\n[profiles.research]\nmodel = "example"\n'
    result = setup.plan_codex(original, '/tmp/a "quoted" path/run.sh')
    assert result.startswith(original.rstrip(b"\n"))
    parsed = tomllib.loads(result.decode())
    entry = parsed["mcp_servers"].pop("gemini-web")
    assert parsed == tomllib.loads(original.decode())
    assert entry["command"] == '/tmp/a "quoted" path/run.sh'
    assert entry["tool_timeout_sec"] > 180
    assert "enabled_tools" not in entry
    assert "auto_approve" not in entry


@pytest.mark.parametrize("planner", [setup.plan_claude, setup.plan_codex])
def test_same_registration_is_byte_for_byte_idempotent(planner):
    initial = planner(None, "/tmp/run.sh")
    assert planner(initial, "/tmp/run.sh") == initial
    with pytest.raises(setup.SetupError, match="different"):
        planner(initial, "/tmp/different.sh")


@pytest.mark.parametrize("planner,raw", [
    (setup.plan_claude, b'{"mcpServers": []}'),
    (setup.plan_claude, b'[]'),
    (setup.plan_codex, b'mcp_servers = "broken"'),
])
def test_invalid_configs_are_not_repaired(planner, raw):
    with pytest.raises(setup.SetupError):
        planner(raw, "/tmp/run.sh")


def test_config_symlink_is_not_followed(tmp_path):
    original = tmp_path / "real"
    original.write_bytes(b"secret")
    alias = tmp_path / "alias"
    alias.symlink_to(original)
    with pytest.raises(setup.SetupError, match="non-regular"):
        setup.read_regular(alias)
    assert original.read_bytes() == b"secret"


def test_private_directory_symlink_is_rejected(tmp_path):
    original = tmp_path / "real"
    original.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    with pytest.raises(setup.SetupError, match="symlinked"):
        setup.private_dir(alias)


def test_active_port_accepts_only_browser_port_file(tmp_path):
    path = tmp_path / "DevToolsActivePort"
    assert setup.active_port(tmp_path) is None
    for raw in ["0\n/devtools/browser/x", "65536\n/devtools/browser/x", "abc\n/devtools/browser/x",
                "9222\nhttp://example.com", "9222", "９２２２\n/devtools/browser/x"]:
        path.write_text(raw)
        with pytest.raises(setup.SetupError):
            setup.active_port(tmp_path)
    path.write_text("50212\n/devtools/browser/registered-id\n")
    assert setup.active_port(tmp_path) == 50212


def test_browser_reuses_verified_endpoint_without_pid_record(tmp_path, monkeypatch):
    data = tmp_path / "data"
    profile = data / "profile"
    profile.mkdir(parents=True)
    path = profile / "DevToolsActivePort"
    path.write_text("50212\n/devtools/browser/test\n")
    monkeypatch.setattr(setup, "runtime_config", lambda: {"data_dir": str(data), "browser": "/never"})
    monkeypatch.setattr(setup, "endpoint_ready", lambda p: True)
    monkeypatch.setattr(setup.subprocess, "Popen", lambda *a, **kw: pytest.fail("must not relaunch"))
    setup.open_browser()
    assert path.read_text() == "50212\n/devtools/browser/test\n"


def test_browser_keeps_unconfirmed_profile_and_does_not_launch(tmp_path, monkeypatch):
    data = tmp_path / "data"
    profile = data / "profile"
    profile.mkdir(parents=True)
    path = profile / "DevToolsActivePort"
    path.write_text("50212\n/devtools/browser/test\n")
    monkeypatch.setattr(setup, "runtime_config", lambda: {"data_dir": str(data), "browser": "/never"})
    monkeypatch.setattr(setup, "endpoint_ready", lambda p: False)
    monkeypatch.setattr(setup.subprocess, "Popen", lambda *a, **kw: pytest.fail("must not launch"))
    with pytest.raises(setup.SetupError, match="preserved"):
        setup.open_browser()
    assert path.exists()


def test_concurrent_browser_start_is_rejected(tmp_path):
    with setup.startup_lock(tmp_path):
        with pytest.raises(setup.SetupError, match="already being started"):
            with setup.startup_lock(tmp_path):
                pytest.fail("must not acquire the same startup lock")
    with setup.startup_lock(tmp_path):
        pass


def _fake_install(tmp_path, monkeypatch):
    import argparse
    source = tmp_path / "source"
    source.mkdir()
    for name in ["package.json", "package-lock.json", "run.sh", "manage.py", "README.md"]:
        (source / name).write_text("{}")
    (source / "src").mkdir()
    (source / "src/server.mjs").write_text("")
    program = tmp_path / "program"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    claude, codex = tmp_path / "claude.json", tmp_path / "config.toml"
    claude.write_text('{"unrelated": "preserve"}')
    codex.write_text('approval_policy = "on-request"\n')
    monkeypatch.setattr(setup, "HERE", source)
    monkeypatch.setattr(setup.subprocess, "check_output", lambda *a, **kw: "24.0.0\n")
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **kw: None)
    return argparse.Namespace(target=tmp_path / "installed", data_dir=tmp_path / "data",
          claude_config=claude, codex_config=codex, node=str(program), npm=str(program),
          browser=str(program), dry_run=False)


def test_registration_failure_restores_configs_and_allows_retry(tmp_path, monkeypatch):
    args = _fake_install(tmp_path, monkeypatch)
    originals = [args.claude_config.read_bytes(), args.codex_config.read_bytes()]
    real_write = setup.atomic_write
    failed = False

    def write(path, content, **kwargs):
        nonlocal failed
        if path == args.codex_config and not failed:
            failed = True
            raise OSError("simulated write failure")
        real_write(path, content, **kwargs)

    monkeypatch.setattr(setup, "atomic_write", write)
    with pytest.raises(OSError, match="simulated"):
        setup.install(args)
    assert args.claude_config.read_bytes() == originals[0]
    assert args.codex_config.read_bytes() == originals[1]
    assert not args.target.exists()
    setup.install(args)
    assert args.target.exists()
    assert "gemini-web" in json.loads(args.claude_config.read_bytes())["mcpServers"]


def test_concurrent_config_edit_is_preserved_with_published_payload(tmp_path, monkeypatch):
    args = _fake_install(tmp_path, monkeypatch)
    real_write = setup.atomic_write

    def write(path, content, **kwargs):
        real_write(path, content, **kwargs)
        if path == args.claude_config and b"gemini-web" in content:
            args.codex_config.write_text('approval_policy = "never"\n')

    monkeypatch.setattr(setup, "atomic_write", write)
    with pytest.raises(setup.SetupError, match="changed before"):
        setup.install(args)
    assert args.codex_config.read_text() == 'approval_policy = "never"\n'
    assert args.target.exists()
