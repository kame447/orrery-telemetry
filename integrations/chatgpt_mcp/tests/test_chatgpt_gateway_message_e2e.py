"""End to end over real ORRERY Mail: an isolated Mail process (temp HOME/DB/socket/port),
synthetic identities only. Never touches the live Mail, dashboard, launchd or Tunnel."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from chatgpt_gateway_support import FakeDashboard, free_port
from test_chatgpt_gateway_local import send
from test_chatgpt_gateway_security import rpc

ROOT = Path(__file__).resolve().parents[3]
for _p in (ROOT / "integrations/codex_app/src", ROOT / "packages/agentstack_mail/src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agentstack_codex_app.agent_mail_client import AgentMailClient, AgentMailError, HttpJsonRpcTransport  # noqa: E402
from agentstack_codex_app.daemon_runtime import KIND, create_identity  # noqa: E402

LIVE_PORTS = {8765, 8770, 8790, 8791, 9250, 18765}
WORKER_TOKEN = "synthetic-worker-owner-token-000000000000"
OTHER_TOKEN = "synthetic-other-owner-token-0000000000000"


def _write(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


@pytest.fixture
def mail(tmp_path, request):
    tmp_path.chmod(0o700)
    scratch = tempfile.TemporaryDirectory(prefix="mcpmsg-", dir="/tmp")  # short Unix socket path
    control = Path(scratch.name) / "m.sock"
    port = free_port()
    assert port not in LIVE_PORTS
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT / "packages/agentstack_mail/src"),
        "AGENTSTACK_MAIL_ENV_FILE": str(tmp_path / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": "sqlite+aiosqlite:///" + str(tmp_path / "mail.sqlite"),
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(tmp_path / "archive"),
        "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": str(tmp_path / "signals"),
        "AGENTSTACK_MAIL_MANAGEMENT_SOCKET": str(control),
        "AGENTSTACK_MAIL_HTTP_HOST": "127.0.0.1",
        "AGENTSTACK_MAIL_HTTP_PORT": str(port),
        "AGENTSTACK_MAIL_HTTP_PATH": "/api/",
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "false",
        "AGENTSTACK_MAIL_LOG_LEVEL": "WARNING",
        "AGENTSTACK_MAIL_HTTP_REQUEST_LOG_ENABLED": "false",
        **getattr(request, "param", {}),
    }
    log = open(tmp_path / "mail.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "agentstack_mail.cli"], env=env, cwd=tmp_path,
                            stdout=log, stderr=log, start_new_session=True)
    url = f"http://127.0.0.1:{port}/api/"
    probe = AgentMailClient(HttpJsonRpcTransport(url, timeout=1, allow_redirects=False))
    client = AgentMailClient(HttpJsonRpcTransport(url, allow_redirects=False))
    try:
        deadline = time.monotonic() + 30
        while True:
            assert proc.poll() is None, "isolated Mail process exited"
            try:
                health = probe._call_tool_object("health_check", {})
                if control.exists():
                    break
            except AgentMailError:
                pass
            assert time.monotonic() < deadline, "isolated Mail startup deadline"
            time.sleep(0.1)
        conn = _write(tmp_path / "connection.json", {
            "kind": "orrery-mail-connection-v1",
            "expected_server_instance_id": health["server_instance_id"],
            "mcp_url": url,
            "management_socket": str(control),
            "runtime_dir": str(tmp_path),
            "http_bearer_mode": "disabled",
        })
        project = str(tmp_path / "project")
        client._call_tool_object("ensure_project", {"human_key": project})
        worker = client._call_tool_object("register_agent", {"project_key": project, "name": "ExampleWorker", "program": "fixture-worker",
                                                              "model": "deterministic", "registration_token": WORKER_TOKEN})
        client._call_tool_object("register_agent", {"project_key": project, "name": "ExampleOther", "program": "fixture-worker",
                                                     "model": "deterministic", "registration_token": OTHER_TOKEN})
        # The operator's one-time step (agentstack-daemon create --operator), on synthetic Mail.
        receipt = create_identity(conn, project_key=project, name="ChatRelay", journal_path=tmp_path / "creation.json")
        profile = _write(tmp_path / "daemon.json", {
            "kind": KIND, "name": "ChatRelay", "agent_id": receipt["agent_id"], "project_key": project,
            "connection": str(conn), "peers": [{"name": "ExampleWorker", "id": worker["id"]}],
            "pause_path": str(tmp_path / "paused"), "lock_path": str(tmp_path / "daemon.lock"),
        })
        yield {"client": client, "project": project, "profile": profile, "receipt": receipt, "worker": worker,
               "proc": proc, "root": tmp_path, "log": tmp_path / "mail.log", "instance": health["server_instance_id"]}
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
        log.close()
        scratch.cleanup()


@pytest.fixture
def gateway(mail, tmp_path):
    from orrery_chatgpt_mcp import pairing
    from orrery_chatgpt_mcp.config import GatewayConfig
    from orrery_chatgpt_mcp.server import build_server

    dash = FakeDashboard()  # answers 404 for /api/edge-messages: observation is "unavailable"
    state = tmp_path / "gw-state"
    secret = pairing.create_secret(state)
    servers = []

    def make(**overrides):
        cfg = dict(pairing_secret=secret, port=free_port(), dashboard_url=dash.url, state_dir=state, message_enabled=True,
                   message_profile=mail["profile"], message_helper_root=ROOT)
        cfg.update(overrides)
        config = GatewayConfig(**cfg).validate()
        server = build_server(config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return config

    make.dashboard = dash
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()
    dash.close()


def call(config, name, args):
    status, body = send(config, rpc("tools/call", {"name": name, "arguments": args}))
    assert status == 200, body
    return body["result"]


def inbox(mail, name="ExampleWorker", token=WORKER_TOKEN):
    return mail["client"].fetch_inbox(project_key=mail["project"], agent_name=name, registration_token=token,
                                      include_bodies=True, limit=50)


def test_message_reaches_the_fictional_agent_once_from_the_dedicated_sender(mail, gateway):
    config = gateway()
    caps = call(config, "orrery_status", {})["structuredContent"]["capabilities"]
    assert caps["message_existing_agent"] is True and caps["message_recipients"] == ["ExampleWorker"]
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "README の誤字を直してください。",
                                                       "subject": "追加指示"})["structuredContent"]
    msg = preview["message"]
    assert msg["to"]["mail_id"] == mail["worker"]["id"] and msg["to"]["program"] == "fixture-worker"
    assert msg["from"] == {"name": "ChatRelay", "mail_id": mail["receipt"]["agent_id"]}
    assert msg["mail_instance"] == mail["instance"]
    assert inbox(mail) == []  # preview sends nothing

    args = {"preview_id": preview["preview_id"], "idempotency_key": "e2e-key-0001", "content_sha256": preview["content_sha256"]}
    out = call(config, "orrery_message_commit", args)
    assert out["isError"] is False, out
    result = out["structuredContent"]
    assert result["outcome"] == "accepted" and isinstance(result["message"]["mail_message_id"], int)

    received = inbox(mail)
    assert len(received) == 1
    got = received[0]
    assert got["from"] == "ChatRelay" and got["sender_id"] == mail["receipt"]["agent_id"]
    assert got["subject"] == "[ChatGPT] 追加指示" and got["body_md"] == msg["body"]
    assert got["id"] == result["message"]["mail_message_id"]

    # Retry with the same key, a second gateway on the same state (restart), and status: still one message.
    assert call(config, "orrery_message_commit", args)["structuredContent"]["replayed"] is True
    restarted = gateway()
    assert call(restarted, "orrery_message_commit", args)["structuredContent"]["outcome"] == "accepted"
    status = call(restarted, "orrery_message_status", {"idempotency_key": "e2e-key-0001"})["structuredContent"]
    assert status["message"]["state"] == "accepted" and status["observation"]["mail_record"] == "unavailable"
    assert len(inbox(mail)) == 1
    assert inbox(mail, "ExampleOther", OTHER_TOKEN) == []


def test_unlisted_agent_cannot_be_messaged(mail, gateway):
    config = gateway()
    out = call(config, "orrery_message_preview", {"recipient": "ExampleOther", "instruction": "hello"})
    assert out["isError"] is True and out["structuredContent"]["error"]["code"] == "recipient_not_allowed"
    assert inbox(mail, "ExampleOther", OTHER_TOKEN) == []


def test_recipient_retired_after_preview_is_not_sent(mail, gateway):
    config = gateway()
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "do it"})["structuredContent"]
    mail["client"].retire_agent(project_key=mail["project"], agent_name="ExampleWorker", registration_token=WORKER_TOKEN)
    out = call(config, "orrery_message_commit", {"preview_id": preview["preview_id"], "idempotency_key": "e2e-key-0002",
                                                 "content_sha256": preview["content_sha256"]})
    assert out["isError"] is True and out["structuredContent"]["error"]["code"] == "recipient_changed"
    status = call(config, "orrery_message_status", {"idempotency_key": "e2e-key-0002"})["structuredContent"]
    assert status["message"]["state"] == "rejected"


def test_paused_sender_and_stopped_mail_fail_closed(mail, gateway):
    config = gateway()
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "do it"})["structuredContent"]
    base = {"preview_id": preview["preview_id"], "content_sha256": preview["content_sha256"]}
    pause = Path(mail["root"] / "paused")
    pause.write_text("{}")
    out = call(config, "orrery_message_commit", {**base, "idempotency_key": "e2e-key-0003"})
    assert out["isError"] is True and out["structuredContent"]["error"]["code"] == "not_sent"
    pause.unlink()
    assert inbox(mail) == []

    second = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "again"})["structuredContent"]
    os.killpg(mail["proc"].pid, signal.SIGTERM)
    mail["proc"].wait(timeout=15)
    out = call(config, "orrery_message_commit", {"preview_id": second["preview_id"], "idempotency_key": "e2e-key-0004",
                                                 "content_sha256": second["content_sha256"]})
    assert out["isError"] is True and out["structuredContent"]["error"]["code"] == "not_sent"


def test_gateway_without_message_settings_offers_no_message_tools(mail, gateway):
    config = gateway(message_enabled=False, message_profile=None)
    status, body = send(config, rpc("tools/list"))
    names = {t["name"] for t in body["result"]["tools"]}
    assert not any(n.startswith("orrery_message") for n in names)
    out = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "x"})
    assert out["isError"] is True
    assert inbox(mail) == []


def test_mail_reservation_conflict_is_reported_as_not_sent(mail, gateway):
    """Audit F2: Mail's structured pre-delivery refusal is not an accepted message."""
    config = gateway()
    mail["client"].reserve_files(project_key=mail["project"], agent_name="ExampleOther", paths=["messages/**"],
                                 ttl_seconds=600, registration_token=OTHER_TOKEN)
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "blocked"})["structuredContent"]
    out = call(config, "orrery_message_commit", {"preview_id": preview["preview_id"], "idempotency_key": "e2e-key-0005",
                                                 "content_sha256": preview["content_sha256"]})
    assert out["isError"] is True
    assert out["structuredContent"]["error"] == {**out["structuredContent"]["error"], "code": "not_sent",
                                                 "reason": "mail-file-reservation-conflict"}
    assert inbox(mail) == []
    status = call(config, "orrery_message_status", {"idempotency_key": "e2e-key-0005"})["structuredContent"]
    assert status["message"]["state"] == "rejected"


def test_received_message_matches_the_preview_exactly(mail, gateway):
    """Audit F3: what arrives is byte-for-byte what was confirmed, with Mail's default image handling on."""
    config = gateway()
    text = "1. `pytest -q` を実行\n2. 結果を [PR](https://example.test/pr) に書く\n\tインデント付き"
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": text})["structuredContent"]
    out = call(config, "orrery_message_commit", {"preview_id": preview["preview_id"], "idempotency_key": "e2e-key-0006",
                                                 "content_sha256": preview["content_sha256"]})["structuredContent"]
    assert out["message"]["body_verified"] is None  # Mail's receipt carries no body; the inbox check below is the proof
    (got,) = inbox(mail)
    assert got["body_md"] == preview["message"]["body"] and got["subject"] == preview["message"]["subject"]
    assert got["importance"] == "normal"
    refused = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": "![x](example.png)"})
    assert refused["isError"] is True


@pytest.mark.parametrize("mail", [{"AGENTSTACK_MAIL_TOOLS_LOG_ENABLED": "false"}], indirect=True)
def test_no_body_in_mail_log_when_tool_logging_is_off(mail, gateway):
    """Audit R3: with Mail's tool log off, the instruction body reaches the inbox and no log."""
    config = gateway()
    marker = "BODY-MARKER-" + "q7w3e9r1"
    preview = call(config, "orrery_message_preview", {"recipient": "ExampleWorker", "instruction": f"do {marker}", "subject": "plain"})["structuredContent"]
    out = call(config, "orrery_message_commit", {"preview_id": preview["preview_id"], "idempotency_key": "e2e-key-0007",
                                                 "content_sha256": preview["content_sha256"]})
    assert out["isError"] is False, out
    log_text = mail["log"].read_text(errors="replace")
    assert marker not in log_text
    assert marker in inbox(mail)[0]["body_md"]


@pytest.mark.parametrize("mail", [{"AGENTSTACK_MAIL_TOOLS_LOG_ENABLED": "false"}], indirect=True)
def test_launchd_pinned_release_optin_connects_to_isolated_mail(mail, tmp_path):
    """Exact launchd argv/env + pinned helper + full delivery to a fictional agent."""
    import plistlib
    import urllib.request
    from orrery_chatgpt_mcp import pairing, service
    from orrery_chatgpt_mcp.helper_release import install_helper_release

    dashboard = FakeDashboard()
    state = tmp_path / "service-state"
    secret = pairing.create_secret(state)
    release, digest = service.install_release(ROOT / "integrations/chatgpt_mcp/src", state / "releases")
    helper, helper_digest = install_helper_release(ROOT, state / "helpers")
    port = free_port()
    assert port not in LIVE_PORTS
    plan = service.ServicePlan(
        python=sys.executable, release_dir=release, digest=digest, state_dir=state,
        port=port, dashboard_url=dashboard.url,
        message_profile=mail["profile"], message_helper_root=helper,
        message_helper_digest=helper_digest,
    )
    preflight = subprocess.run([
        sys.executable, "-I", "-S", "-B", "-c",
        "import sys; from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
        "from orrery_chatgpt_mcp import service;"
        "p=service.ServicePlan(python=sys.executable,release_dir=Path(sys.argv[2]),"
        "digest='f'*64,state_dir=Path(sys.argv[3]),message_profile=Path(sys.argv[4]),"
        "message_helper_root=Path(sys.argv[5]));"
        "service._preflight_message_sender(p);print('ok')",
        str(ROOT / "integrations/chatgpt_mcp/src"), str(release), str(state),
        str(mail["profile"]), str(helper),
    ], capture_output=True, text=True, timeout=16, env={"HOME": str(tmp_path)})
    assert preflight.returncode == 0 and preflight.stdout.strip() == "ok", preflight.stderr

    spec = plistlib.loads(service.render_plist(plan))
    env = {**spec["EnvironmentVariables"], "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    output = open(tmp_path / "service.log", "wb")
    proc = subprocess.Popen(spec["ProgramArguments"], cwd=spec["WorkingDirectory"],
                            env=env, stdout=output, stderr=output)
    try:
        url = f"http://127.0.0.1:{port}/mcp/{secret}"
        payload = json.dumps({"jsonrpc": "2.0", "id": 20, "method": "tools/call",
                              "params": {"name": "orrery_status", "arguments": {}}}).encode()
        deadline = time.monotonic() + 18
        while True:
            assert proc.poll() is None, "pinned service exited before connecting to synthetic Mail"
            try:
                request = urllib.request.Request(url, data=payload, headers={
                    "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                })
                with urllib.request.urlopen(request, timeout=2) as response:
                    result = json.load(response)["result"]["structuredContent"]
                break
            except (OSError, ValueError):
                assert time.monotonic() < deadline, "isolated pinned gateway did not answer"
                time.sleep(0.2)
        assert result["capabilities"]["spawn_enabled_on_server"] is False
        assert result["capabilities"]["message_existing_agent"] is True
        assert result["capabilities"]["message_recipients"] == ["ExampleWorker"]
        assert mail["client"].fetch_inbox(project_key=mail["project"], agent_name="ExampleWorker",
                                          registration_token=WORKER_TOKEN, include_bodies=True, limit=10) == []

        def call_mcp(name, arguments):
            request = urllib.request.Request(url, data=json.dumps({
                "jsonrpc": "2.0", "id": 21, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }).encode(), headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            })
            with urllib.request.urlopen(request, timeout=6) as response:
                return json.load(response)["result"]

        preview_result = call_mcp("orrery_message_preview", {
            "recipient": "ExampleWorker",
            "subject": "service integration",
            "instruction": "isolated opt-in service E2E",
        })
        assert preview_result["isError"] is False, preview_result
        preview = preview_result["structuredContent"]
        receipt = call_mcp("orrery_message_commit", {
            "preview_id": preview["preview_id"],
            "idempotency_key": "optin-e2e-0001",
            "content_sha256": preview["content_sha256"],
        })
        assert receipt["isError"] is False, receipt
        assert receipt["structuredContent"]["outcome"] == "accepted"
        inbox = mail["client"].fetch_inbox(
            project_key=mail["project"], agent_name="ExampleWorker",
            registration_token=WORKER_TOKEN, include_bodies=True, limit=10)
        assert len(inbox) == 1 and inbox[0]["from"] == "ChatRelay"
        assert "isolated opt-in service E2E" in inbox[0]["body_md"]
        replay = call_mcp("orrery_message_commit", {
            "preview_id": preview["preview_id"], "idempotency_key": "optin-e2e-0001",
            "content_sha256": preview["content_sha256"],
        })
        assert replay["structuredContent"]["replayed"] is True
        assert len(mail["client"].fetch_inbox(
            project_key=mail["project"], agent_name="ExampleWorker",
            registration_token=WORKER_TOKEN, include_bodies=True, limit=10)) == 1
    finally:
        proc.terminate()
        proc.wait(timeout=12)
        output.close()
        dashboard.close()


def test_isolated_mail_candidate_admission_and_new_recipient_delivery(mail, gateway):
    """Real temporary Mail; synthetic trusted spawn receipt, never a live user agent."""
    from orrery_chatgpt_mcp.auto_allowlist import admit_mcp_spawn

    token = "synthetic-quartz-owner-token-000000000000"
    registered = mail["client"]._call_tool_object("register_agent", {
        "project_key": mail["project"], "name": "QuartzTesla",
        "program": "claude-code", "model": "fixture",
        "registration_token": token, "create_only": True,
    })
    mail["client"]._call_tool_object("set_contact_policy", {
        "project_key": mail["project"], "agent_name": "QuartzTesla",
        "policy": "open",
    })
    peer = mail["client"].whois(project_key=mail["project"], agent_name="QuartzTesla")
    assert type(registered["id"]) is int and peer["id"] == registered["id"]
    assert type(peer["project_id"]) is int and isinstance(peer["inception_ts"], str)

    binding = {
        "child_name": "QuartzTesla",
        "provider": "claude",
        "mail_agent_id": registered["id"],
        "mail_instance_id": mail["instance"],
        "mail_project_key": mail["project"],
        "mail_project_id": peer["project_id"],
        "mail_registered_at": peer["inception_ts"],
    }
    ledger = {"name": "QuartzTesla", "state": "accepted",
              "preview_id": "a" * 64, "mcp_authorized": True, "result": binding}
    ready = {"name": "QuartzTesla", "state": "ready", "result": dict(binding)}

    # The first lookup is through a temporary candidate pin. Until admission
    # succeeds, the operator profile still authorizes only ExampleWorker.
    original = mail["profile"].read_bytes()
    with pytest.raises(Exception, match="opt_in_required"):
        admit_mcp_spawn(enabled=False, ledger=ledger, launch=ready,
                        profile_path=mail["profile"], helper_root=ROOT)
    assert mail["profile"].read_bytes() == original
    assert admit_mcp_spawn(enabled=True, ledger=ledger, launch=ready,
                           profile_path=mail["profile"], helper_root=ROOT) == "registered"
    assert json.loads(mail["profile"].read_text())["peers"] == [
        {"name": "ExampleWorker", "id": mail["worker"]["id"]},
        {"name": "QuartzTesla", "id": registered["id"]},
    ]

    config = gateway()
    instruction = "Test instruction for an isolated synthetic recipient"
    preview = call(config, "orrery_message_preview", {
        "recipient": "QuartzTesla", "instruction": instruction,
        "subject": "isolated candidate recipient",
    })
    assert preview["isError"] is False, preview
    prepared = preview["structuredContent"]
    sent = call(config, "orrery_message_commit", {
        "preview_id": prepared["preview_id"],
        "idempotency_key": "candidate-mail-e2e-0001",
        "content_sha256": prepared["content_sha256"],
    })
    assert sent["isError"] is False, sent
    assert sent["structuredContent"]["outcome"] == "accepted"
    received = mail["client"].fetch_inbox(
        project_key=mail["project"], agent_name="QuartzTesla",
        registration_token=token, include_bodies=True, limit=20,
    )
    assert len(received) == 1
    assert received[0]["body_md"] == prepared["message"]["body"]
    ack = mail["client"].acknowledge_message(
        project_key=mail["project"], agent_name="QuartzTesla",
        registration_token=token, message_id=received[0]["id"],
    )
    assert ack["acknowledged"] is True and ack["read_at"] and ack["acknowledged_at"]
    # A synthetic completion reply to the exact thread, read through the
    # same dedicated daemon identity and pinned recipient as production.
    completed = "Completed isolated fixture task"
    mail["client"].send_message(
        project_key=mail["project"], agent_name="QuartzTesla",
        registration_token=token, to=["ChatRelay"],
        subject="Re: isolated candidate recipient", body_md=completed,
        thread_id=received[0]["thread_id"],
    )
    from orrery_chatgpt_mcp.messaging import DaemonSender
    with DaemonSender(mail["profile"], ROOT).session() as session:
        replies = session._call("fetch_inbox", {"include_bodies": True, "limit": 20})
    assert len(replies) == 1
    assert replies[0]["from"] == "QuartzTesla"
    assert replies[0]["sender_id"] == registered["id"]
    assert replies[0]["thread_id"] == received[0]["thread_id"]
    assert replies[0]["body_md"] == completed
    assert call(config, "orrery_message_commit", {
        "preview_id": prepared["preview_id"],
        "idempotency_key": "candidate-mail-e2e-0001",
        "content_sha256": prepared["content_sha256"],
    })["structuredContent"]["replayed"] is True
    assert len(mail["client"].fetch_inbox(project_key=mail["project"],
               agent_name="QuartzTesla", registration_token=token,
               include_bodies=True, limit=20)) == 1


@pytest.mark.parametrize("full_profile", [False, True], ids=["available-slot", "full-profile"])
def test_pinned_gateway_auto_admits_only_approved_spawn_after_restart(mail, tmp_path, full_profile):
    """Pinned gateway process and real isolated Mail, synthetic dashboard launch.

    The fixture implements the exclusive registration receipt contract but
    never launches a real provider or touches the user's dashboard/Mail.
    """
    import plistlib
    import urllib.request
    from orrery_chatgpt_mcp import pairing, service
    from orrery_chatgpt_mcp.helper_release import install_helper_release

    dashboard = FakeDashboard()
    state = tmp_path / "auto-service"
    secret = pairing.create_secret(state)
    release, digest = service.install_release(ROOT / "integrations/chatgpt_mcp/src", state / "releases")
    helper, helper_digest = install_helper_release(ROOT, state / "helpers")
    token = "synthetic-worker-for-spawn-0000000000000000"
    created = []
    name = "QuartzTesla"

    def synthetic_spawn(payload):
        assert payload["mail_create_only"] is True and payload["standalone"] is True
        assert payload["name"] == name
        if payload.get("dry_run"):
            return 200, dict(ok=True, dry_run=True, mail_create_only=True,
                             model="claude-opus", provider="claude")
        registered = mail["client"]._call_tool_object("register_agent", {
            "project_key": mail["project"], "name": name, "program": "claude-code",
            "model": "fixture", "registration_token": token, "create_only": True,
        })
        mail["client"]._call_tool_object("set_contact_policy", {
            "project_key": mail["project"], "agent_name": name, "policy": "open",
        })
        peer = mail["client"].whois(project_key=mail["project"], agent_name=name)
        binding = dict(child_name=name, provider="claude", mail_agent_id=registered["id"],
                       mail_instance_id=mail["instance"], mail_project_key=mail["project"],
                       mail_project_id=peer["project_id"], mail_registered_at=peer["inception_ts"])
        created.append(binding)
        dashboard.spawn_status[name] = dict(name=name, state="launching", result=None, ok=True)
        return 200, dict(ok=True, pending=True, model="claude-opus", **binding)

    if full_profile:
        profile = json.loads(mail["profile"].read_text())
        for i in range(15):
            peer_name = f"CapacityPeer{i}"
            peer = mail["client"]._call_tool_object("register_agent", {
                "project_key": mail["project"], "name": peer_name,
                "program": "fixture-worker", "model": "deterministic",
                "registration_token": f"synthetic-capacity-peer-token-{i:02d}-000000000000",
                "create_only": True,
            })
            profile["peers"].append({"name": peer_name, "id": peer["id"]})
        assert len(profile["peers"]) == 16
        _write(mail["profile"], profile)

    dashboard.spawn_hook = synthetic_spawn
    port = free_port()
    assert port not in LIVE_PORTS
    plan = service.ServicePlan(
        python=sys.executable, release_dir=release, digest=digest, state_dir=state,
        port=port, dashboard_url=dashboard.url, spawn_dirs={"fixture": str(tmp_path)},
        spawn_approval="chat", message_profile=mail["profile"], message_helper_root=helper,
        message_helper_digest=helper_digest, auto_register_spawned=True,
    )
    spec = plistlib.loads(service.render_plist(plan))
    assert spec["EnvironmentVariables"]["ORRERY_MCP_AUTO_REGISTER_SPAWNED"] == "1"
    env = {**spec["EnvironmentVariables"], "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    url = f"http://127.0.0.1:{port}/mcp/{secret}"
    log = open(tmp_path / "auto-service.log", "ab")
    proc = None

    def call_mcp(name, arguments):
        request = urllib.request.Request(url, data=json.dumps({
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }).encode(), headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(request, timeout=8) as response:
            result = json.load(response)["result"]
        return result

    def start():
        nonlocal proc
        proc = subprocess.Popen(spec["ProgramArguments"], cwd=spec["WorkingDirectory"],
                                env=env, stdout=log, stderr=log)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert proc.poll() is None, "isolated pinned gateway exited"
            try:
                result = call_mcp("orrery_status", {})["structuredContent"]
                assert result["capabilities"]["auto_register_spawned"] is True
                return
            except OSError:
                time.sleep(0.1)
        pytest.fail("isolated pinned gateway did not answer")

    def stop():
        nonlocal proc
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=15)
            proc = None

    try:
        start()
        original = mail["profile"].read_bytes()
        preview = call_mcp("orrery_spawn_preview", {
            "directory": "fixture", "task": "isolated spawn", "name": name,
        })["structuredContent"]
        assert preview["launch"]["auto_register_recipient"] is True
        assert created == [] and mail["profile"].read_bytes() == original
        args = dict(preview_id=preview["preview_id"], idempotency_key="auto-spawn-001")
        committed = call_mcp("orrery_spawn_commit", args)["structuredContent"]
        assert committed["outcome"] == "accepted"
        assert committed["recipient_registration"]["state"] == "pending"
        assert len(created) == 1 and mail["profile"].read_bytes() == original
        # The service restarts before readiness. Durable approved receipt, no
        # new spawn or second registration; the worker resumes independently.
        stop()
        dashboard.spawn_status[name] = dict(name=name, state="ready", result=created[0], ok=True)
        start()
        deadline = time.monotonic() + 20
        expected_state = "not_registered" if full_profile else "registered"
        while time.monotonic() < deadline:
            result = call_mcp("orrery_spawn_status", {"name": name})["structuredContent"]
            if result["recipient_registration"]["state"] == expected_state:
                break
            assert result["recipient_registration"]["state"] == "pending", result
            time.sleep(0.2)
        else:
            pytest.fail("isolated worker did not reconcile approved spawn")
        assert call_mcp("orrery_spawn_commit", args)["structuredContent"]["replayed"] is True
        assert len(created) == 1
        if full_profile:
            assert result["recipient_registration"] == {
                "state": "not_registered", "reason": "allowlist_full",
            }
            assert mail["profile"].read_bytes() == original
            denied = call_mcp("orrery_message_preview", {
                "recipient": name, "instruction": "must not be delivered",
            })
            assert denied["isError"] is True
            assert denied["structuredContent"]["error"]["code"] == "recipient_not_allowed"
            assert mail["client"].fetch_inbox(
                project_key=mail["project"], agent_name=name,
                registration_token=token, include_bodies=True, limit=20,
            ) == []
            stop()
            start()
            persisted = call_mcp("orrery_spawn_status", {"name": name})["structuredContent"]
            assert persisted["recipient_registration"] == result["recipient_registration"]
            assert mail["profile"].read_bytes() == original
            return
        assert json.loads(mail["profile"].read_text())["peers"] == [
            {"name": "ExampleWorker", "id": mail["worker"]["id"]},
            {"name": name, "id": created[0]["mail_agent_id"]},
        ]
        denied = call_mcp("orrery_message_preview", {"recipient": "ExampleOther", "instruction": "not allowed"})
        assert denied["isError"] is True
        msg = call_mcp("orrery_message_preview", {
            "recipient": name, "instruction": "isolated approved recipient",
        })["structuredContent"]
        args = dict(preview_id=msg["preview_id"], content_sha256=msg["content_sha256"],
                    idempotency_key="auto-msg-001")
        assert call_mcp("orrery_message_commit", args)["structuredContent"]["outcome"] == "accepted"
        received = mail["client"].fetch_inbox(
            project_key=mail["project"], agent_name=name, registration_token=token, include_bodies=True, limit=20)
        assert len(received) == 1 and received[0]["body_md"] == msg["message"]["body"]
        ack = mail["client"].acknowledge_message(
            project_key=mail["project"], agent_name=name, registration_token=token, message_id=received[0]["id"])
        assert ack["acknowledged"] is True and ack["read_at"] and ack["acknowledged_at"]
        mail["client"].send_message(
            project_key=mail["project"], agent_name=name, registration_token=token,
            to=["ChatRelay"], subject="Completion", body_md="Done", thread_id=received[0]["thread_id"])
        from orrery_chatgpt_mcp.messaging import DaemonSender
        with DaemonSender(mail["profile"], ROOT).session() as session:
            replies = session._call("fetch_inbox", {"include_bodies": True, "limit": 20})
        assert len(replies) == 1 and replies[0]["sender_id"] == created[0]["mail_agent_id"]
        assert replies[0]["thread_id"] == received[0]["thread_id"] and replies[0]["body_md"] == "Done"
        assert call_mcp("orrery_message_commit", args)["structuredContent"]["replayed"] is True
        assert len(mail["client"].fetch_inbox(project_key=mail["project"], agent_name=name,
                   registration_token=token, include_bodies=True, limit=20)) == 1
    finally:
        stop()
        log.close()
        dashboard.close()


def test_running_policy_delivers_to_new_agent_without_individual_registration(mail, gateway):
    profile = json.loads(mail["profile"].read_text())
    profile.update(recipient_policy="running_agents", peers=[])
    _write(mail["profile"], profile)
    gateway.dashboard.agents = [
        {"name": "ExampleWorker", "category": "agent", "running": True,
         "program": "fixture-worker", "mail_linked": True},
    ]
    config = gateway()
    caps = call(config, "orrery_status", {})["structuredContent"]["capabilities"]
    assert caps["message_recipient_policy"] == "running_agents"
    assert caps["message_recipients"] == ["ExampleWorker"]
    gateway.dashboard.agents.append({
        "name": "ExampleOther", "category": "agent", "running": True,
        "program": "fixture-worker", "mail_linked": True,
    })
    caps = call(config, "orrery_status", {})["structuredContent"]["capabilities"]
    assert caps["message_recipients"] == ["ExampleOther", "ExampleWorker"]
    out = call(config, "orrery_message_preview", {"recipient": "ExampleOther", "instruction": "synthetic test"})
    assert not out["isError"], out
    p = out["structuredContent"]
    assert inbox(mail, "ExampleOther", OTHER_TOKEN) == []
    args = {"preview_id": p["preview_id"], "idempotency_key": "running-e2e-0001",
            "content_sha256": p["content_sha256"]}
    out = call(config, "orrery_message_commit", args)
    assert not out["isError"], out
    assert out["structuredContent"]["outcome"] == "accepted"
    assert len(inbox(mail, "ExampleOther", OTHER_TOKEN)) == 1
    assert call(config, "orrery_message_commit", args)["structuredContent"]["replayed"]
    assert len(inbox(mail, "ExampleOther", OTHER_TOKEN)) == 1
    assert inbox(mail) == []
    assert json.loads(mail["profile"].read_text()) == profile
    gateway.dashboard.agents[1]["running"] = False
    out = call(config, "orrery_message_preview", {"recipient": "ExampleOther", "instruction": "do not deliver"})
    assert out["isError"] and out["structuredContent"]["error"]["code"] == "recipient_not_allowed"
