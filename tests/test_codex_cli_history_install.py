"""Exercise the core installer's history registration without a real Codex home."""

import json
import os
from pathlib import Path
import pty
import re
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "agentstack-codex-app@agentstack-local"
FAKE_CODEX = r'''
import json
import os
from pathlib import Path
import shutil
import sys

home = Path(os.environ["CODEX_HOME"])
log = Path(os.environ["CODEX_TEST_COMMANDS"])
registry = home / "registry.json"
state = json.loads(registry.read_text())
args = sys.argv[1:]

def note(command):
    with log.open("a") as stream:
        stream.write(json.dumps(command) + "\n")

note(args)
assert os.environ["CODEX_TEST_LAUNCH_CONTEXT"] == "selected"
if args == ["--version"]:
    print("codex-cli 0.169.0")
elif args == ["plugin", "list", "--json"]:
    print(json.dumps({"installed": state["installed"]}))
elif args == ["plugin", "marketplace", "list", "--json"]:
    print(json.dumps({"marketplaces": state["marketplaces"]}))
elif args[:3] == ["plugin", "marketplace", "add"]:
    root = args[3]
    assert not state["marketplaces"]
    state["marketplaces"].append({
        "name": "agentstack-local", "root": root,
        "marketplaceSource": {"sourceType": "local", "source": root},
    })
    registry.write_text(json.dumps(state))
elif args == ["plugin", "add", "agentstack-codex-app@agentstack-local", "--json"]:
    source = Path(state["marketplaces"][0]["root"]) / "plugins/agentstack-codex-app"
    version = json.loads((source / ".codex-plugin/plugin.json").read_text())["version"]
    selected = home / "plugins/cache/agentstack-local/agentstack-codex-app" / version
    shutil.copytree(source, selected)
    plugin = {"pluginId": args[2], "name": "agentstack-codex-app", "version": version,
              "marketplaceName": "agentstack-local", "installedPath": str(selected)}
    state["installed"].append(dict(plugin, enabled=True))
    registry.write_text(json.dumps(state))
    print(json.dumps(plugin))
elif args == ["app-server"]:
    plugin = state["installed"][0]
    hooks_path = Path(plugin["installedPath"]) / "hooks/hooks.json"
    definitions = json.loads(hooks_path.read_text())["hooks"]
    hooks = [
        {"eventName": event, "matcher": group.get("matcher"), "handler": handler,
         "source": "plugin", "sourcePath": str(hooks_path), "pluginId": plugin["pluginId"],
         "key": handler["command"] + event, "currentHash": "fixture", "trustStatus": "untrusted",
         "timeoutSec": handler["timeoutSec"], "enabled": False}
        for event, groups in definitions.items()
        for group in groups for handler in group["hooks"]
    ]
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        note([method])
        if "id" not in request:
            continue
        assert method in {"initialize", "hooks/list"}, method
        result = {}
        if method == "hooks/list":
            result["data"] = [{"cwd": str(Path.cwd()), "hooks": hooks, "errors": []}]
        print(json.dumps({"id": request["id"], "result": result}), flush=True)
else:
    raise SystemExit("unexpected CLI command: " + repr(args))
'''


@pytest.fixture
def core_install(tmp_path):
    home = tmp_path / "home"
    codex_home = home / "custom codex home"
    codex_home.mkdir(parents=True)
    registry = codex_home / "registry.json"
    registry.write_text(json.dumps({"installed": [], "marketplaces": []}))
    integration = home / ".agentstack/integrations/codex_app"
    shutil.copytree(ROOT / "integrations/codex_app", integration)
    project = tmp_path / "project"
    project.mkdir()
    log = tmp_path / "commands"
    codex = tmp_path / "codex"
    codex.write_text(f"#!{sys.executable}\n" + FAKE_CODEX)
    codex.chmod(0o700)
    source = (ROOT / "scripts/install.sh").read_text()
    install_history = re.search(r"^install_codex_cli_history\(\) \{\n.*?^\}", source, re.M | re.S).group()
    shell = ('set -euo pipefail\nsay() { printf "%s\\n" "$*"; }\nwarn() { say "$*" >&2; }\n'
             + install_history + '\ninstall_codex_cli_history')
    base_env = {
        "HOME": str(home), "CODEX_HOME": str(codex_home), "PATH": "/usr/bin:/bin",
        "CODEX_TEST_COMMANDS": str(log), "CODEX_CONTEXT_AVAILABLE": "1",
        "CODEX_BIN_SETTING": str(codex), "CHILD_SHELL": "/bin/bash",
        "CODEX_CHILD_PATH_SETUP": "export CODEX_TEST_LAUNCH_CONTEXT=selected",
        "SCRIPT_DIR": str(ROOT / "scripts"), "PYTHON_BIN": sys.executable,
        "INSTALL_DIR": str(home / ".agentstack"), "RUNTIME_DIR": str(home / ".agentstack/runtime"),
        "MCP_URL": "http://127.0.0.1:1/mcp", "MAIL_ENV": str(tmp_path / "mail.env"),
        "PROJECT_KEY": str(project), "TIER": "tier1", "DRY_RUN": "false",
        "ASSUME_YES": "0", "CODEX_HISTORY_PLUGIN": "false",
    }

    def run(*, reply=None, **settings):
        command = ["/bin/bash", "-c", shell]
        options = dict(cwd=project, env=base_env | settings, capture_output=True, text=True, timeout=15)
        if reply is None:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, **options)
        else:
            master, slave = pty.openpty()
            try:
                os.write(master, (reply + "\n").encode())
                result = subprocess.run(command, stdin=slave, **options)
            finally:
                os.close(master)
                os.close(slave)
        assert result.returncode == 0, result.stderr
        return result.stdout + result.stderr

    def commands():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return run, commands, codex_home, integration


@pytest.mark.parametrize("explicit", [False, True], ids=["interactive", "flag"])
def test_core_install_registers_once_with_plugin_consent(core_install, explicit):
    run, commands, codex_home, integration = core_install
    options = {"CODEX_HISTORY_PLUGIN": "true"} if explicit else {"reply": "yes"}
    output = run(**options)
    assert "history plugin registered" in output
    assert "/hooks" in output and "start a new Codex child" in output
    assert "already enabled" in run(**options)
    assert commands().count(["plugin", "marketplace", "add", str(integration / "marketplace"), "--json"]) == 1
    assert commands().count(["plugin", "add", PLUGIN_ID, "--json"]) == 1
    assert ["hooks/list"] in commands()
    assert ["config/batchWrite"] not in commands()
    assert not (codex_home / "config.toml").exists()
    receipt = json.loads((integration / "install-state.json").read_text())
    assert receipt["hook_trust"] == "needs_review"
    assert receipt["service"]["kind"] == "disabled"
    assert receipt["shared_codex_home"] == str(codex_home)
    assert not (integration / "env.sh").exists()


@pytest.mark.parametrize(("options", "guidance"), [
    ({"ASSUME_YES": "1"}, "--codex-history-plugin"),
    ({"reply": "no"}, "Register the ORRERY Codex CLI history plugin"),
    ({"DRY_RUN": "true", "CODEX_HISTORY_PLUGIN": "true"}, "DRY-RUN"),
])
def test_core_install_leaves_absent_plugin_without_consent(core_install, options, guidance):
    run, commands, _, integration = core_install
    assert guidance in run(**options)
    assert all("add" not in command for command in commands())
    assert not (integration / "marketplace").exists()


def test_core_install_preserves_user_disabled_history(core_install):
    run, commands, codex_home, _ = core_install
    config = codex_home / "config.toml"
    original = f'[plugins."{PLUGIN_ID}"]\nenabled = false\n'
    config.write_text(original)
    assert "disabled in the user's configuration" in run(CODEX_HISTORY_PLUGIN="true")
    assert config.read_text() == original
    assert commands() == [["--version"]]


def test_core_install_without_codex_cli_skips_history(core_install):
    run, commands, _, integration = core_install
    assert "Codex CLI was not found" in run(CODEX_CONTEXT_AVAILABLE="0", CODEX_HISTORY_PLUGIN="true")
    assert not commands()
    assert not (integration / "marketplace").exists()


def test_reviewed_history_hook_binds_a_new_child_and_resumes_the_same_rollout(core_install, tmp_path):
    run, _, codex_home, integration = core_install
    run(CODEX_HISTORY_PLUGIN="true")
    install = json.loads((integration / "install-state.json").read_text())
    selected = Path(install["plugin"]["selected_path"])
    hook = selected / "scripts/run-hook.sh"
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    session_id = "01d13f58-8e1a-7777-a3d8-e2ba243cdb49"
    transcript = codex_home / "rollout.jsonl"
    transcript.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": session_id, "cwd": str(project),
    }}) + "\n")
    prepare = [
        sys.executable, str(ROOT / "hooks/prepare-codex-session-binding.py"),
        "--runtime-dir", str(runtime), "--agent-id", "73", "--agent-name", "TestChild",
        "--project-key", str(project), "--launch-origin", "child", "--codex-mcp-profile", "inherit",
    ]
    env = {
        "HOME": str(codex_home.parent), "CODEX_HOME": str(codex_home), "PATH": "/usr/bin:/bin",
        "AGENTSTACK_PYTHON": sys.executable, "AGENTSTACK_CODEX_APP_INSTALL_DIR": str(integration),
    }

    for kind in ("startup", "resume"):
        args = prepare + ["--launch-kind", kind]
        if kind == "resume":
            args += ["--resume-session-id", session_id]
        result = subprocess.run(args, env=env, check=True, capture_output=True, text=True, timeout=5)
        binding, launch_id = result.stdout.strip().split("\t")
        # The fake CLI simulates the SessionStart delivery after manual approval.
        result = subprocess.run(
            [str(hook)], cwd=project, check=True, capture_output=True, text=True, timeout=5,
            env=env | {"AGENTSTACK_CODEX_LAUNCH_BINDING": binding, "AGENTSTACK_CODEX_LAUNCH_ID": launch_id},
            input=json.dumps({"hook_event_name": "SessionStart", "source": kind,
                              "session_id": session_id, "transcript_path": str(transcript)}),
        )
        receipt = json.loads((runtime / "session_index/73.json").read_text())
        assert receipt["launch_id"] == launch_id and receipt["launch_kind"] == kind
        assert receipt["session_id"] == session_id
        assert receipt["transcript_path"] == str(transcript.resolve())
