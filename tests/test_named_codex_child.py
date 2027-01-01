"""A named Codex account started as a parented child and resumed: synthetic homes only."""
import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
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
from test_gemini_new_agent import gemini_env, _isolated_claude_catalog, _no_live_gemini_catalog  # noqa: F401
from test_gemini_new_agent import isolate_codex_discovery_cache  # noqa: F401
from test_resume_tools_change import NAME, SID, stopped  # noqa: F401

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


def test_a_named_account_reads_speed_choices_from_its_own_catalog(monkeypatch, preview_env):
    directory, _ = preview_env
    home = _lab(directory)
    monkeypatch.setattr(server, "named_codex_providers", lambda: [_account(home)])
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda:
                        server.codex_models.LauncherPolicy(binary="/selected/codex", version=(0, 160, 1)))
    request = _payload(directory, dry_run=True, speed="fast")
    assert server.do_spawn(request)["error_code"] == "speed_catalog_unavailable"

    (home / "models_cache.json").write_text(json.dumps({
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "models": [{"slug": "gpt-6.1-sol", "visibility": "list", "service_tiers": [{"id": "priority"}],
                    "supported_reasoning_levels": [{"effort": "high"}]}]}))
    result = server.do_spawn(request)
    assert result["ok"], result
    assert result["argv"][result["argv"].index("--speed") + 1] == "fast"

    # Only the settings of the chosen account count.
    default = directory / "default"
    default.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(default))
    off = "[features]\nfast_mode = false\n"
    (default / "config.toml").write_text(off)
    assert server.do_spawn(request)["ok"]
    (default / "config.toml").unlink()
    with (home / "config.toml").open("a") as config:
        config.write(off)
    # A real start is refused before any registration: preview_env forbids Mail calls.
    assert server.do_spawn(dict(request, dry_run=False))["error_code"] == "speed_not_declared"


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


def test_named_model_resume_keeps_only_its_own_per_tool_approval(policy_env, monkeypatch):
    import socket
    import tomllib
    from hooks import child_tools

    tmp_path, project = policy_env
    home, runtime = _lab(tmp_path), tmp_path / "runtime-named-mcp"
    default = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(default))
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_APPROVAL", "on-request")
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "on")
    for key in ("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "AGENTSTACK_NAMED_CODEX_HOME",
                "AGENTSTACK_NAMED_CODEX_ID", "AGENTSTACK_CODEX_BIN", "AGENTSTACK_MCP_PROXY",
                "AGENTSTACK_PYTHON", "AGENTSTACK_TOOLS_CHANGE_GENERATION"):
        monkeypatch.delenv(key, raising=False)

    def policy(tool: str, server: str) -> str:
        return ('[mcp_servers.fixture]\n'
                f'command = "/synthetic/{server}"\n'
                'disabled_tools = ["blocked_write"]\n'
                f'[mcp_servers.fixture.tools.{tool}]\napproval_mode = "approve"\n'
                '[mcp_servers.fixture.tools.review_write]\napproval_mode = "prompt"\n')

    lab_config, default_config = home / "config.toml", default / "config.toml"
    _write_private(lab_config, 'approval_policy = "on-request"\nsandbox_mode = "workspace-write"\n'
                   + lab_config.read_text() + policy("lab_read", "lab-server"))
    _write_private(default_config, default_config.read_text() + policy("personal_read", "personal-server"))
    project_config = project / ".codex" / "config.toml"
    _write_private(project_config, '[mcp_servers.fixture]\ncommand = "/synthetic/project-server"\n'
                   'disabled_tools = ["lab_read", "blocked_write"]\n'
                   '[mcp_servers.fixture.tools.review_write]\napproval_mode = "prompt"\n')
    sources = {p: p.read_bytes() for p in (lab_config, default_config, project_config)}
    _seed_child_identity(runtime, project, write_home=False, state_updates={
        **_named_state(home), "codex_mcp_profile": "inherit"})
    child_tools.write_codex_record(
        os.fspath(child_resume.tools_record_path(runtime, AGENT)),
        child_tools.normalize("default", {"mcp": ["fixture"]}))

    attempted, builds = [], []
    def forbidden(*args, **kwargs):
        attempted.append(True)
        raise AssertionError("native CLI/process/network is outside this fixture")

    # Simulate only the Python build-home helper process, using the real
    # build_home entry point in this process. No shell or Codex CLI runs.
    def helper(command, **kwargs):
        assert Path(command[1]).name == "child_resume.py" and command[2] == "build-home"
        args = dict(zip(command[3::2], command[4::2]))
        assert args["--source"] == str(home) and args["--work-dir"] == str(project)
        assert args["--mcp-profile"] == "inherit"
        builds.append(args)
        with monkeypatch.context() as scoped:
            for key in ("AGENTSTACK_NAMED_CODEX_HOME", "AGENTSTACK_NAMED_CODEX_ID",
                        "AGENTSTACK_TOOLS_CHANGE_GENERATION", "AGENTSTACK_CODEX_BIN"):
                if key in kwargs["env"]:
                    scoped.setenv(key, kwargs["env"][key])
                else:
                    scoped.delenv(key, raising=False)
            child_resume.build_home(
                home=Path(args["--home"]), source=Path(args["--source"]), runner=Path(args["--runner"]),
                child=args["--child"], project_key=args["--project-key"],
                token_file=Path(args["--token-file"]), mcp_url=args["--mcp-url"],
                mail_env=args["--mail-env"], runtime_dir=Path(args["--runtime-dir"]),
                bearer_mode=args["--bearer-mode"], python_bin=args["--python-bin"],
                mcp_profile=args["--mcp-profile"], overlay_setting=args["--overlay"],
                work_dir=Path(args["--work-dir"]), screen_generation=args["--screen-generation"])
        return subprocess.CompletedProcess(command, 0, "", "")

    process_api = SimpleNamespace(**vars(subprocess))
    process_api.run, process_api.Popen = helper, forbidden
    monkeypatch.setattr(server, "subprocess", process_api)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(child_resume, "_observed_local_hook_trust", lambda *_: [])
    checks = []
    monkeypatch.setattr(server, "named_codex_providers", lambda: [_account(home, checks=checks)])
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {"category": "gone", "program": "codex-cli"})
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: False)
    monkeypatch.setattr(server, "_tmux_run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(server, "_worktree_git_common_dir", lambda cwd: None)
    monkeypatch.setattr(server, "_resume_capability", lambda *_a, **_k: "ready")
    monkeypatch.setattr(server, "_launch_model_choice", lambda *_a: {"model": "next-model", "effort": None})

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime,
        start=lambda name: server.do_jump(name, model="next-model", open_terminal=False))
    assert result["ok"] and result["model"] == "next-model", result
    assert len(builds) == len(launched) == 1 and not attempted
    assert checks and checks[0]["codex_home"] == home
    command = " ".join(launched[0])
    assert " -m next-model" in command and "AGENTSTACK_CODEX_MODEL=next-model" in command
    assert "--sandbox workspace-write" in command and "--ask-for-approval on-request" in command
    assert "danger-full-access" not in command
    generated = runtime / "child-agents" / f"{AGENT}.codex-home" / "config.toml"
    parsed = tomllib.loads(generated.read_text())
    fixture = parsed["mcp_servers"]["fixture"]
    assert fixture["command"] == "/synthetic/lab-server"
    assert fixture["tools"] == {"lab_read": {"approval_mode": "approve"}, "review_write": {"approval_mode": "prompt"}}
    assert fixture["disabled_tools"] == ["blocked_write"]
    assert fixture["enabled"] is True and fixture["required"] is True
    assert "default_tools_approval_mode" not in fixture
    assert set(parsed["mcp_servers"]["orrery-mail"]["tools"]) == set(child_resume.CHILD_PROXY_TOOLS)
    assert parsed["approval_policy"] == "on-request" and parsed["sandbox_mode"] == "workspace-write"
    assert {p: p.read_bytes() for p in sources} == sources
    retained = json.loads((runtime / "child-agents" / f"{AGENT}.json").read_text(encoding="utf-8"))
    assert retained["named_codex_home"] == str(home) and retained["named_codex_id"] == "lab"
    assert retained["codex_mcp_profile"] == "inherit" and not retained.get("full_access")
    assert not retained.get("restart_access") and not retained.get("permission_adoption")
    # The project layer remains unchanged and the same cwd is passed to the
    # native process. Effective native project precedence is not run here.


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


ROOT = Path(__file__).resolve().parents[1]
KEYS = ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN")
REAL_FORECAST = server._resume_capability  # the `stopped` fixture replaces it
# Records, for every way it is started, only how many of the three keys it sees.
COUNTING_CODEX = """#!%(python)s
import json, os, sys
with open(%(log)r, 'a') as log:
    phase = open(%(phase)r).read()
    log.write('%%s %%s %%d\\n' %% (phase, sys.argv[1], sum(k in os.environ for k in %(keys)r)))
if sys.argv[1] == '--version':
    print('codex-cli 0.171.0')
elif sys.argv[1] == '--help':
    print('  --ask-for-approval <POLICY>')
elif sys.argv[1] == 'app-server':
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request:
            continue
        result = {}
        if request['method'] == 'account/read':
            result = {'account': {'type': 'chatgpt', 'email': 'lab@example.test'}}
        elif request['method'] == 'hooks/list':
            result = {'data': [{'cwd': request['params']['cwds'][0], 'hooks': %(rows)r}]}
        print(json.dumps({'id': request['id'], 'result': result}), flush=True)
"""


@pytest.mark.parametrize("stopped", ["codex"], indirect=True)
def test_no_codex_process_of_a_named_account_sees_an_api_key(stopped, tmp_path, monkeypatch):
    runtime, _, _, state = stopped
    project = Path(state["project_key"])
    home = _lab(tmp_path)
    home.parent.chmod(0o700)
    _write_private(home / "account.json", json.dumps({"email": "lab@example.test"}))
    with (home / "config.toml").open("a") as stream:
        stream.write('[mcp_servers.reader]\ncommand = "/bin/true"\n')
    plugin = "agentstack-codex-app@agentstack-local"
    cached = home / "plugins/cache/agentstack-local/agentstack-codex-app/0.1.0"
    shutil.copytree(ROOT / "integrations/codex_app/plugin", cached)
    definition = cached / "hooks/hooks.json"
    rows = []
    for event, groups in json.loads(definition.read_text())["hooks"].items():
        for matcher, handler in [(group.get("matcher"), handler) for group in groups
                                 for handler in group["hooks"]]:
            rows.append(dict(source="plugin", sourcePath=str(definition.resolve()), isManaged=False,
                             pluginId=plugin, eventName=event, key=f"{plugin}:{len(rows)}", matcher=matcher,
                             currentHash="sha256:fixture", handler=handler, timeoutSec=handler["timeoutSec"],
                             trustStatus="trusted", enabled=True))
    log, phase = tmp_path / "codex.log", tmp_path / "phase"
    fake = tmp_path / "counting" / "codex"
    fake.parent.mkdir()
    fake.write_text(COUNTING_CODEX % dict(python=sys.executable, log=str(log), phase=str(phase),
                                          keys=KEYS, rows=rows))
    fake.chmod(0o700)
    stub = tmp_path / "stub.sh"  # stands for bootstrap and cleanup, and counts too
    stub.write_text(f'"{fake}" shell-helper\n')
    keys = dict.fromkeys(KEYS, "synthetic")
    for key, value in dict(keys, HOME=tmp_path, AGENTSTACK_HOME=ROOT, AGENTSTACK_HOOKS_DIR=ROOT / "hooks",
                           AGENTSTACK_CODEX_BIN=fake, AGENTSTACK_CHILD_SHELL="/bin/bash",
                           AGENTSTACK_CODEX_ACCOUNTS_DIR=home.parent, CODEX_HOME=tmp_path / "source",
                           AGENTSTACK_LABEL_PREFIX="org.agentstack.test.named-codex").items():
        monkeypatch.setenv(key, str(value))
    server.codex_models._VERSION_CACHE.clear()

    def shell(command, env):
        completed = subprocess.run(["/bin/bash", "-c", command], env=env, cwd=project, text=True,
                                   capture_output=True, timeout=20)
        assert completed.returncode == 0, completed.stderr[-500:]

    # Spawn: the dashboard's version probe and login check.
    phase.write_text("spawn")
    started = []
    monkeypatch.setattr(server, "spawn_with_launch_spec",
                        lambda *args: started.append(args) or {"ok": True})
    assert server.do_spawn(_payload(project))["ok"] and started

    # Spawn: the launcher itself, then the shell it hands to tmux.
    phase.write_text("launcher")
    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    env, args = _codex_child(launch_dir, "BlueLab")
    env.update(keys, CODEX_HOME=str(home), AGENTSTACK_NAMED_CODEX_HOME=str(home),
               AGENTSTACK_NAMED_CODEX_ID="lab", AGENTSTACK_CODEX_BIN=str(fake))
    result = _spawn(env, args)
    assert result.returncode == 0, result.stderr[-800:]
    [call] = [row.split("\034") for row in Path(env["FAKE_TMUX_LOG"]).read_text().split("\035\n")
              if "CALL\034new-session" in row]
    pane = dict(call[i + 1].split("=", 1) for i, arg in enumerate(call) if arg == "-e")
    command = shlex.split(call[-1])[-1].replace('"$AGENTSTACK_HOOKS_DIR/cleanup-child-agent.sh"', str(stub))
    task = tmp_path / "task"
    task.write_text("synthetic")
    phase.write_text("child")
    shell(command, {**env, **pane, **keys, "AGENTSTACK_CODEX_PROMPT_FILE": str(task)})

    # The retained child, as the launcher above records a named one.
    saved = runtime / "child-agents" / f"{NAME}.json"
    child_resume._atomic_json(saved, dict(json.loads(saved.read_text()),
                                          named_codex_home=str(home), named_codex_id="lab"))
    launched = []
    for launcher in ("_launch_resume_tmux", "_launch_claude_resume_tmux"):
        monkeypatch.setattr(server, launcher, lambda argv, **k: launched.append(argv) or {
            "ok": True, "adapter": "fixture", "tmux_identity": "$1|1|1"})
    monkeypatch.setattr(server, "_await_codex_permission_resume", lambda *a, **k: True)

    def resume_shell():
        inner = launched[-1][-1]
        inner = inner.replace(shlex.quote(str(ROOT / "hooks/cleanup-child-agent.sh")), str(stub))
        inner = inner.replace(f"source {shlex.quote(str(ROOT / 'bin/agentstack-codex-bootstrap'))} "
                              f"{shlex.quote(str(project))}", f"source {stub}")
        shell(inner, {**keys, "PATH": os.defpath, "HOME": str(tmp_path)})

    phase.write_text("forecast")
    server.codex_models._VERSION_CACHE.clear()
    assert REAL_FORECAST(NAME, "codex", category="gone", open_terminal=False) == "ready"

    phase.write_text("resume")
    server.codex_models._VERSION_CACHE.clear()
    result = server._do_resume_codex(NAME, open_terminal=False)
    assert result["ok"], result
    resume_shell()

    phase.write_text("permission")
    server.codex_models._VERSION_CACHE.clear()
    change = {"history_session_id": SID, "computer_use": "off"}
    assert server.do_jump(NAME, permission=change, check_only=True)["ok"]
    result = server.do_jump(NAME, permission=change, open_terminal=False)
    assert result["ok"], result
    resume_shell()

    # A retirement run from the dashboard asks the account's CLI for its hooks.
    phase.write_text("retire")
    assert child_resume._observed_local_hook_trust(home, project)

    seen = [line.split() for line in log.read_text().splitlines()]
    assert not [row for row in seen if row[2] != "0"], seen
    kinds = {(row[0], row[1]) for row in seen}
    assert {("spawn", "--version"), ("spawn", "app-server"), ("launcher", "app-server"),
            ("child", "-C"), ("child", "shell-helper"), ("forecast", "--version"),
            ("resume", "app-server"), ("resume", "resume"), ("resume", "shell-helper"),
            ("permission", "app-server"), ("permission", "resume"), ("retire", "app-server")} <= kinds, seen


def test_the_dashboard_hands_a_named_launcher_no_api_key(monkeypatch, gemini_env):
    from dashboard import provider_server as server  # the module this fixture isolates

    home = _lab(gemini_env.tmp)
    for key in KEYS:
        monkeypatch.setenv(key, "synthetic")
    monkeypatch.setattr(server, "named_codex_providers", lambda: [_account(home)])
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda:
                        server.codex_models.LauncherPolicy(binary="/selected/codex", version=(0, 160, 1)))

    result = server.do_spawn(_payload(gemini_env.repo, name="Sunny-Curie", parent="Parent"))

    assert result.get("ok"), result
    [(_, options)] = gemini_env.launches.for_script(gemini_env.claude_launcher)
    assert options["env"]["AGENTSTACK_NAMED_CODEX_HOME"] == str(home)
    assert not [key for key in KEYS if key in options["env"]]
