"""A named Codex account started as a parented child and resumed: synthetic homes only."""
import json
import os
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import server
from hooks import child_resume
from test_spawn_child_parent_lineage import _codex_child, _codex_servers, _spawn, _state
from test_codex_resume_flags import (  # noqa: F401
    AGENT, AGENT_ID, OWNER_TOKEN, _invoke_resume_entry, _seed_child_identity, _write_private,
    policy_env,
)
from test_spawn_dry_run import preview_env  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX home isolation")


def _lab(root: Path, *, plugin: bool = True) -> Path:
    home = root / "accounts" / "lab"
    home.mkdir(parents=True, mode=0o700)
    enabled = "true" if plugin else "false"
    _write_private(home / "config.toml", 'cli_auth_credentials_store = "file"\n'
                   f'[plugins."agentstack-codex-app@agentstack-local"]\nenabled = {enabled}\n')
    _write_private(home / "auth.json", json.dumps({"fixture": "lab"}))
    return home


def _account(home: Path, *, login_ok: bool = True, checks: list | None = None,
             command: str = "/fixture/codex"):
    def reader(command, **options):
        if checks is not None:
            checks.append(options)
        if not login_ok:
            raise ValueError("another account")

    return SimpleNamespace(provider_name="codex:lab", codex_home=home, command=command,
                           timeout=1, expected_email="lab@example.test", _reader=reader)


def _payload(directory: Path, **extra):
    return dict({"parent": "ParentFixture", "task": "review", "dir": str(directory), "provider": "codex",
                 "model": "gpt-6.1-sol", "effort": "high", "codex_account": "lab"}, **extra)


def test_a_parented_spawn_is_pinned_to_the_account(monkeypatch, preview_env):
    directory, _ = preview_env
    home = _lab(directory)
    monkeypatch.setattr(server, "named_codex_providers", lambda: [_account(home)])
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda:
                        server.codex_models.LauncherPolicy(binary="/selected/codex", version=(0, 160, 1)))

    result = server.do_spawn(_payload(directory, dry_run=True))

    assert result["ok"], result
    assert result["launcher_env"]["AGENTSTACK_NAMED_CODEX_HOME"] == str(home)
    assert result["launcher_env"]["AGENTSTACK_NAMED_CODEX_ID"] == "lab"


def test_a_parented_spawn_checks_the_login_before_registration(monkeypatch, preview_env):
    directory, _ = preview_env
    home, checks = _lab(directory), []
    monkeypatch.setattr(server, "named_codex_providers",
                        lambda: [_account(home, login_ok=False, checks=checks)])

    result = server.do_spawn(_payload(directory))

    assert result == {"ok": False, "error": "Named Codex account could not be verified"}
    assert checks[0]["codex_home"] == home and checks[0]["expected_email"] == "lab@example.test"


@pytest.mark.parametrize("named", [True, False])
def test_parent_hook_trust_is_not_carried_into_a_named_account(tmp_path, monkeypatch, named):
    home = _lab(tmp_path)
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, tmp_path, write_home=False, state_updates={"program": "codex"})
    runner = tmp_path / "run-mcp.sh"
    runner.write_text("#!/bin/sh\n")
    runner.chmod(0o700)
    inherited, preferred = [], []
    monkeypatch.setattr(child_resume, "_inherit_parent_hook_trust",
                        lambda text, *args, **kwargs: inherited.append(args) or text)
    # The default account's approval, offered when the plugin cache is shared.
    monkeypatch.setattr(child_resume, "_prefer_current_user_plugin_trust",
                        lambda *args: preferred.append(args))
    if named:
        monkeypatch.setenv("AGENTSTACK_NAMED_CODEX_HOME", str(home))
        monkeypatch.setenv("AGENTSTACK_NAMED_CODEX_ID", "lab")
    else:
        monkeypatch.delenv("AGENTSTACK_NAMED_CODEX_HOME", raising=False)

    child_resume.build_home(
        home=runtime / "child-agents" / f"{AGENT}.codex-home", source=home, runner=runner, child=AGENT,
        project_key=str(tmp_path), token_file=runtime / f"agent_token_{AGENT}",
        mcp_url="http://127.0.0.1:18765/mcp", mail_env=str(tmp_path / "mail.env"), runtime_dir=runtime,
        bearer_mode="auto", python_bin="", mcp_profile="inherit", parent_agent="ParentFixture")

    assert bool(inherited) is not named and bool(preferred) is not named


def _named_state(home: Path) -> dict:
    return {"named_codex_home": str(home), "named_codex_id": "lab", "parent_agent": "ParentFixture"}


def test_resume_reopens_a_named_child_in_the_same_account(policy_env, monkeypatch):
    tmp_path, project = policy_env
    home, runtime, checks = _lab(tmp_path), tmp_path / "runtime-named", []
    _seed_child_identity(runtime, project, state_updates=_named_state(home), write_home=False)
    # The CLI the login is checked with is the one resumed, not the one on PATH.
    verified = tmp_path / "verified cli" / "codex"
    monkeypatch.setattr(server, "named_codex_providers",
                        lambda: [_account(home, checks=checks, command=str(verified))])
    monkeypatch.setattr(server.shutil, "which", lambda name: None)

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is True, result
    assert checks and checks[0]["codex_home"] == home
    child_home = runtime / "child-agents" / f"{AGENT}.codex-home"
    assert (child_home / "auth.json").resolve() == (home / "auth.json").resolve()
    state = json.loads((runtime / "child-agents" / f"{AGENT}.json").read_text())
    assert state["named_codex_home"] == str(home) and state["named_codex_id"] == "lab"
    assert "AGENTSTACK_NAMED_CODEX_CHILD=1" in launched[0]
    assert "PARENT_AGENT=ParentFixture" in launched[0]

    # Run the launched shell with a fake CLI: it sees the lab login and no key.
    bin_dir = verified.parent
    bin_dir.mkdir()
    (tmp_path / "other-bin").mkdir()
    (tmp_path / "other-bin/codex").write_text("#!/bin/sh\necho other\n")
    (tmp_path / "other-bin/codex").chmod(0o700)
    (bin_dir / "codex").write_text('#!/bin/sh\ncat "$CODEX_HOME/auth.json"\n'
                                   'printf " %s%s%s" "$CODEX_API_KEY" "$CODEX_ACCESS_TOKEN" "$OPENAI_API_KEY"\n')
    (bin_dir / "codex").chmod(0o700)
    (tmp_path / "installed-agentstack/hooks/cleanup-child-agent.sh").write_text("exit 0\n")
    completed = subprocess.run(
        ["/bin/bash", "-c", launched[0][-1]], text=True, capture_output=True, timeout=10,
        env={"PATH": f"{tmp_path / 'other-bin'}:{os.defpath}", "HOME": str(tmp_path), "CODEX_API_KEY": "personal",
             "CODEX_ACCESS_TOKEN": "personal", "OPENAI_API_KEY": "personal"})
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == '{"fixture": "lab"} '
    assert server._resume_capability(AGENT, "codex", category="gone", open_terminal=False) == "ready"


@pytest.mark.parametrize("problem", ["login", "unregistered", "other_home", "plugin"])
def test_resume_refuses_a_named_child_whose_account_is_not_verified(policy_env, monkeypatch, problem):
    tmp_path, project = policy_env
    home, runtime = _lab(tmp_path, plugin=problem != "plugin"), tmp_path / "runtime-refused"
    _seed_child_identity(runtime, project, state_updates=_named_state(home), write_home=False)
    other = tmp_path / "accounts" / "other"
    other.mkdir(mode=0o700)
    accounts = {"unregistered": [], "other_home": [_account(other)]}.get(
        problem, [_account(home, login_ok=problem != "login")])
    monkeypatch.setattr(server, "named_codex_providers", lambda: accounts)

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is False, result
    assert launched == []
    assert not (runtime / "child-agents" / f"{AGENT}.codex-home").exists()


def test_the_launcher_starts_a_named_child_under_its_parent(tmp_path):
    env, args = _codex_child(tmp_path, "BlueLab")
    source = Path(env["CODEX_HOME"])
    # What the dashboard adds for `codex_account`.
    env.update(AGENTSTACK_NAMED_CODEX_HOME=str(source), AGENTSTACK_NAMED_CODEX_ID="lab")

    result = _spawn(env, args)

    assert result.returncode == 0, result.stderr
    state = _state(env, "BlueLab")
    assert state["named_codex_home"] == str(source) and state["named_codex_id"] == "lab"
    assert state["parent_agent"] == env["PARENT_AGENT"]
    child_home = Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / "BlueLab.codex-home"
    launch = Path(env["FAKE_TMUX_LOG"]).read_text(encoding="utf-8")
    assert f"CODEX_HOME={child_home}" in launch and "AGENTSTACK_NAMED_CODEX_CHILD=1" in launch
    for server_config in _codex_servers(env, "BlueLab").values():
        assert server_config["env"]["AGENTSTACK_PROXY_PARENT_AGENT"] == env["PARENT_AGENT"]
