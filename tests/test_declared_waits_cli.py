"""Run the actual CLI in independent processes against a disposable roster."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest
from dashboard import declared_waits as dw

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agentstack-declared-wait"
PROJECT = "/fixture"


def row(name="Kid", revision="rev1"):
    return {"name": name, "project_key": PROJECT, "running": True,
            "mail_linked": True, "act_state": "wait", "session_action_revision": revision}


@pytest.fixture
def roster(tmp_path):
    state = {"agents": [row(), row("Parent", "rev2")], "scope_mode": "project"}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            payload = json.dumps({"ts": time.time(), **state}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    config = tmp_path / "idle-watch.json"
    config.write_text(json.dumps({"projects": {PROJECT: {
        "enabled": True, "parent": "Parent", "wait_policy": "declared", "stale": 5}}}))

    def cli(*args, scope=("--project", PROJECT)):
        return subprocess.run([sys.executable, str(CLI), "--runtime", str(tmp_path),
                               "--port", str(httpd.server_port), *scope, *args],
                              text=True, capture_output=True, timeout=10, cwd=ROOT)

    try:
        yield state, cli, requests
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)


def register(cli, reason="CI fixture", ttl="60"):
    return cli("begin", "--agent", "Kid", "--reason", reason, "--ttl", ttl)


def test_cli_and_independent_monitor_share_registry(tmp_path, roster):
    state, cli, requests = roster
    registered = register(cli)
    assert registered.returncode == 0, registered.stderr
    ticket = registered.stdout.strip()
    retry = register(cli, ttl="600")
    assert retry.returncode == 0 and retry.stdout.strip() == ticket
    status = cli("status")
    assert status.returncode == 0, status.stderr
    records = json.loads(status.stdout)
    assert len(records) == 1 and records[0]["reason"] == "CI fixture"
    deadline = records[0]["deadline"]
    assert 0 < deadline - time.time() <= 60
    # Two independent monitor processes observe the same ticket; at most one
    # notification is claimed, even if the monitor restarts.
    script = """
import json, logging, sys
from dashboard import declared_waits as dw
root, project, deadline = sys.argv[1:]
rows = json.loads(sys.stdin.read())
monitor = dw.Monitor(dw.Registry(root), lambda p,w: print(w['reason']), logging)
monitor.tick(project, {}, rows, float(deadline))
"""
    command = [sys.executable, "-c", script, str(tmp_path), PROJECT, str(deadline)]
    runs = [subprocess.run(command, input=json.dumps(state["agents"]),
                           text=True, capture_output=True, cwd=ROOT, timeout=10)
            for _ in range(2)]
    assert [r.returncode for r in runs] == [0, 0]
    assert [r.stdout.strip() for r in runs] == ["CI fixture", ""]
    assert json.loads(cli("status").stdout)[0]["notified"] == 1
    before = len(requests)
    assert cli("close", "--agent", "Kid", "--ticket", ticket).returncode == 0
    assert len(requests) == before  # close is local, no extra roster read
    assert json.loads(cli("status").stdout) == []


@pytest.mark.parametrize("update", [
    {"degraded": True}, {"truncated": True}, {"error": "unavailable"},
    {"ok": False}, {"agents": ["bad"]}, {"ts": 1},
    {"ts": 9999999999}, {"scope_mode": "instance", "mail_instance_id": "i"},
    {"runtime_mode": "fresh"}, {"agents": [row(), row()]},
])
def test_cli_refuses_incomplete_stale_or_ambiguous_roster(tmp_path, roster, update):
    state, cli, _ = roster
    state.update(update)
    failed = register(cli)
    assert failed.returncode == 1
    assert not dw.Registry(tmp_path).path.exists()


def test_cli_requires_explicit_opt_in(tmp_path, roster):
    _, cli, requests = roster
    (tmp_path / "idle-watch.json").unlink()
    failed = register(cli)
    assert failed.returncode == 1
    assert "opted in" in failed.stderr
    assert not requests
    assert not dw.Registry(tmp_path).path.exists()


def test_old_revision_disappears_and_old_ticket_cannot_close_new_one(tmp_path, roster):
    state, cli, _ = roster
    old = register(cli).stdout.strip()
    state["agents"][0]["session_action_revision"] = "new-generation"
    assert json.loads(cli("status").stdout) == []
    new = register(cli).stdout.strip()
    assert old != new
    assert cli("close", "--agent", "Kid", "--ticket", old).returncode == 1
    assert json.loads(cli("status").stdout)[0]["ticket"] == new


INSTANCE = "123456781234123412341234567890ab"
HYPHENATED = "12345678-1234-1234-1234-1234567890ab"


def instance_roster(tmp_path, roster):
    state, cli, requests = roster
    state.update(scope_mode="instance", mail_instance_id=HYPHENATED,
                 agents=[dict(name="Twin", mail_instance_id=INSTANCE, mail_agent_id=7,
                              observation={"state": "observed"}, act_state="wait",
                              running=True, session_action_revision="rev1")])
    (tmp_path / "idle-watch.json").write_text(json.dumps({"instances": {
        INSTANCE: {"enabled": True, "wait_policy": "declared"}}}))
    def run(*args):
        return cli(*args, scope=("--instance", HYPHENATED))
    return state, run, requests


def test_instance_cli_registers_and_closes_exact_ticket(tmp_path, roster):
    state, cli, requests = instance_roster(tmp_path, roster)
    registered = cli("begin", "--agent-id", "7", "--reason", "CI", "--ttl", "60")
    assert registered.returncode == 0, registered.stderr
    ticket = registered.stdout.strip()
    record = json.loads(cli("status").stdout)[0]
    assert record["mail_agent_id"] == 7 and record["mail_instance_id"] == INSTANCE
    assert record["ticket"] == ticket
    state["agents"][0]["name"] = "Renamed"
    assert json.loads(cli("status").stdout)[0]["name"] == "Renamed"
    assert cli("begin", "--agent", "Renamed", "--reason", "CI", "--ttl", "60").returncode == 1
    before = len(requests)
    assert cli("close", "--agent-id", "7", "--ticket", ticket).returncode == 0
    assert len(requests) == before
    assert json.loads(cli("status").stdout) == []
    assert not dw.Registry(tmp_path).path.exists()


@pytest.mark.parametrize("bad", [
    {"scope_mode": "project"}, {"mail_instance_id": "a" * 32}, {"runtime_mode": "fresh"},
    {"observation_truncated": True}, {"ts": 1},
])
def test_instance_cli_rejects_wrong_or_unusable_roster(tmp_path, roster, bad):
    state, cli, _ = instance_roster(tmp_path, roster)
    state.update(bad)
    failed = cli("begin", "--agent-id", "7", "--reason", "CI", "--ttl", "60")
    assert failed.returncode == 1
    assert not dw.Registry(tmp_path, instance=True).path.exists()


def test_installed_launcher_uses_selected_python_and_runtime(tmp_path):
    import shutil
    install = tmp_path / "install"
    binaries = install / "bin"
    (binaries / "lib").mkdir(parents=True)
    (install / "dashboard").mkdir()
    runtime = install / "runtime"
    runtime.mkdir(mode=0o700)
    shutil.copy2(ROOT / "scripts/lib/agentstack-declared-wait-launcher.sh",
                 binaries / "agentstack-declared-wait")
    shutil.copy2(ROOT / "bin/lib/global-client-loader.sh",
                 binaries / "lib/global-client-loader.sh")
    shutil.copy2(CLI, binaries / "agentstack-declared-wait.py")
    for name in ("declared_waits.py", "idle_watch.py"):
        shutil.copy2(ROOT / "dashboard" / name, install / "dashboard" / name)
    import shlex
    import os
    (install / "env.sh").write_text(
        "export AGENTSTACK_RUNTIME_MODE=legacy\n"
        f"export AGENTSTACK_PYTHON={shlex.quote(sys.executable)}\n"
        f"export AGENTSTACK_RUNTIME_DIR={shlex.quote(str(runtime))}\n")
    registry = dw.Registry(runtime)
    ticket = registry.begin(PROJECT, "Kid", "rev1", "CI", 60, 100)
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENTSTACK_")}
    env["AGENTSTACK_PYTHON"] = "/invalid/ambient/python"
    command = [str(binaries / "agentstack-declared-wait"), "--project", PROJECT,
               "close", "--agent", "Kid", "--ticket", ticket]
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True,
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "closed"
    assert registry.list(PROJECT) == []
    ticket = registry.begin(PROJECT, "Kid", "rev1", "CI", 60, 100)
    result = subprocess.run([*command[:-1], ticket], cwd=tmp_path,
                            env=dict(env, AGENTSTACK_FRESH_CLIENT_CONTEXT="/not-a-context"),
                            text=True, capture_output=True, timeout=10)
    assert result.returncode != 0
    assert registry.list(PROJECT)[0]["ticket"] == ticket
