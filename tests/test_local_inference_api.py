"""Local model controls never expose a generic command or credentials API."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard import local_inference


@contextlib.contextmanager
def manager(monkeypatch, tmp_path, reply, *, socket_mode=0o600):
    temporary = tempfile.TemporaryDirectory(prefix="orr-li-")
    runtime = Path(temporary.name)
    directory = runtime / "orrery-local-inference"
    directory.mkdir(mode=0o700)
    path = directory / "lifecycle.sock"
    received = []
    errors = []
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    os.chmod(path, socket_mode)
    listener.listen(1)
    listener.settimeout(2)
    monkeypatch.setattr(local_inference, "_runtime_directory", lambda: runtime)
    monkeypatch.setattr(local_inference.sys, "platform", "linux")

    def serve():
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                with connection.makefile("rb") as reader:
                    received.append(json.loads(reader.readline(4096)))
                raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode() + b"\n"
                connection.sendall(raw)
        except (OSError, ValueError) as exc:
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        yield received
    finally:
        listener.close()
        worker.join(3)
        assert not worker.is_alive()
        temporary.cleanup()


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux credentials required")
def test_not_configured_is_passive(monkeypatch, tmp_path):
    monkeypatch.setattr(local_inference, "_runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(local_inference.sys, "platform", "linux")
    assert local_inference.status() == (
        200, {"supported": False, "reason": "manager_not_configured"})
    assert local_inference.action({"action": "load", "model": "Qwen4"})[0] == 503
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux credentials required")
def test_catalog_uses_private_manager_and_does_not_load(monkeypatch, tmp_path):
    body = {"supported": True, "phase": "idle", "models": [{"id": "Qwen4", "state": "unloaded"}]}
    with manager(monkeypatch, tmp_path, {"status": 200, "body": body}) as received:
        assert local_inference.status() == (200, body)
    assert received == [{"action": "status"}]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux credentials required")
@pytest.mark.parametrize("code", [202, 409])
def test_action_preserves_async_or_busy_status(monkeypatch, tmp_path, code):
    body = {"supported": True, "phase": "loading"} if code == 202 else {"error": "model_in_use"}
    request = {"action": "load", "model": "org/Qwen4-IQ4_XS"}
    with manager(monkeypatch, tmp_path, {"status": code, "body": body}) as received:
        assert local_inference.action(request) == (code, body)
    assert received == [request]


@pytest.mark.parametrize("payload", [
    None, [], {}, {"action": []}, {"action": "status"}, {"action": "load"},
    {"action": "load", "model": "Qwen4", "unit": "chosen.service"},
    {"action": "load", "model": "Qwen4", "command": ["chosen"]},
    {"action": "unload", "model": "Qwen4", "force": True},
    {"action": "load", "model": "line\nline"},
    {"action": "load", "model": "model@host"},
    {"action": "load", "model": "x" * 257},
    {"action": "configure", "idle_seconds": True},
    {"action": "configure", "idle_seconds": 59},
    {"action": "configure", "idle_seconds": 3601},
    {"action": "configure", "idle_seconds": 300, "model": "Qwen4"},
])
def test_invalid_actions_never_reach_manager(monkeypatch, payload):
    def unexpected(_):
        pytest.fail("invalid request reached the manager")
    monkeypatch.setattr(local_inference, "_exchange", unexpected)
    assert local_inference.action(payload)[0] == 400


@pytest.mark.parametrize("seconds", [60, 300, 3600])
def test_configuration_limits(seconds):
    request = {"action": "configure", "idle_seconds": seconds}
    assert local_inference.validate_action(request) == request


def test_model_id_matches_manager_registry_length():
    request = {"action": "load", "model": "x" * 256}
    assert local_inference.validate_action(request) == request


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux credentials required")
def test_unsafe_runtime_is_rejected(monkeypatch, tmp_path):
    directory = tmp_path / "orrery-local-inference"
    directory.mkdir(mode=0o755)
    monkeypatch.setattr(local_inference, "_runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(local_inference.sys, "platform", "linux")
    assert local_inference.status() == (
        503, {"supported": False, "error": "unsafe_local_inference_runtime"})


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux credentials required")
@pytest.mark.parametrize("reply", [
    b"not json\n", b'{}\n', b'{"status":200,"body":[]}\n',
    b'{"status":true,"body":{}}\n', b'{"status":302,"body":{}}\n',
    b'{"status":200,"body":{"gpu":NaN}}\n',
    b'{}', b"x" * (local_inference.MAX_REPLY_BYTES + 1) + b"\n",
])
def test_bad_manager_reply_is_not_forwarded(monkeypatch, tmp_path, reply):
    with manager(monkeypatch, tmp_path, reply):
        assert local_inference.status() == (
            503, {"supported": False, "error": "local_inference_unavailable"})


def test_other_platform_is_unsupported_without_socket(monkeypatch):
    monkeypatch.setattr(local_inference.sys, "platform", "darwin")
    monkeypatch.setattr(local_inference, "_runtime_directory", lambda: pytest.fail("socket access"))
    assert local_inference.status() == (
        200, {"supported": False, "reason": "unsupported_platform"})


@pytest.mark.parametrize("mode", ["legacy", "fresh"])
def test_readonly_adapter_accepts_additive_api_generation_without_controls(mode):
    from integrations.chatgpt_mcp.src.orrery_chatgpt_mcp import model

    class Dashboard:
        calls = []

        def read(self, path):
            self.calls.append(path)
            if path == "/api/version":
                version = {"name": "orrery-telemetry", "api": 86,
                           "local_inference": mode == "legacy"}
                if mode == "fresh":
                    version.update(runtime_mode="fresh", mail_instance_id="0" * 32, capabilities={})
                return version
            if mode == "fresh":
                return {"agents": [], "mail_instance_id": "0" * 32}
            return {"agents": [], "project_key": "/fixture", "history_days": 30}

    source = Dashboard()
    result = model.snapshot(source, mode, project_key="/fixture" if mode == "legacy" else None)
    assert result.api == 86 and result.agents == []
    assert source.calls == ["/api/version", model.LEGACY_ROSTER_PATH if mode == "legacy" else "/api/agents"]
    with pytest.raises(model.DashboardError, match="route not permitted"):
        model.Dashboard("http://127.0.0.1:1").read(local_inference.GET_PATH)


@contextlib.contextmanager
def dashboard_http(monkeypatch, *, remote=False):
    from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
    from dashboard import server

    install_offline_quotas(server, monkeypatch=monkeypatch)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_roster_scope", lambda: {"scope_mode": "project"})
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    monkeypatch.delenv("AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS", raising=False)

    class RemoteHandler(server.Handler):
        def setup(self):
            super().setup()
            self.client_address = ("192.0.2.42", self.client_address[1])

    with dashboard_http_fixture(server, handler=RemoteHandler if remote else None) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()

        def request(method, path, payload=None, *, raw=None, headers=None):
            supplied = dict(headers or {})
            if payload is not None:
                raw = json.dumps(payload).encode()
                supplied.setdefault("Content-Type", "application/json")
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                connection.request(method, path, raw, supplied)
                response = connection.getresponse()
                body = response.read()
                return response.status, json.loads(body) if body.startswith(b"{") else body
            finally:
                connection.close()

        try:
            yield request
        finally:
            httpd.shutdown()
            worker.join(3)
            assert not worker.is_alive()


def test_dashboard_http_actions_and_capability(monkeypatch):
    calls = []

    def exchange(payload):
        calls.append(payload)
        code = 200 if payload["action"] == "status" else 202
        return code, {"supported": True, "phase": "idle" if code == 200 else "loading"}

    monkeypatch.setattr(local_inference, "_exchange", exchange)
    with dashboard_http(monkeypatch) as request:
        status, version = request("GET", "/api/version")
        assert status == 200 and version["api"] >= 86 and version["local_inference"] is True
        assert request("GET", local_inference.GET_PATH) == (200, {"supported": True, "phase": "idle"})
        assert calls == [{"action": "status"}]
        payload = {"action": "load", "model": "Qwen4"}
        assert request("POST", local_inference.ACTION_PATH, payload)[0] == 202
        assert calls[-1] == payload
        assert request("POST", local_inference.ACTION_PATH, {"action": "configure", "idle_seconds": 300})[0] == 202
        admitted = len(calls)
        assert request("POST", local_inference.ACTION_PATH, raw=b"{}")[0] == 415
        assert request("POST", local_inference.ACTION_PATH, payload,
                       headers={"Origin": "https://foreign.example"})[0] == 403
        assert request("GET", local_inference.GET_PATH,
                       headers={"Origin": "https://foreign.example"})[0] == 403
        assert request("POST", local_inference.ACTION_PATH, {**payload, "force": True})[0] == 400
        assert request("POST", local_inference.ACTION_PATH, raw=b"x" * 1025,
                       headers={"Content-Type": "application/json"})[0] == 413
        assert request("GET", local_inference.GET_PATH + "?model=Qwen4")[0] == 400
        assert request("POST", local_inference.ACTION_PATH + "?force=1", payload)[0] == 400
        assert len(calls) == admitted


def test_dashboard_http_denies_non_loopback_before_manager(monkeypatch):
    monkeypatch.setattr(local_inference, "_exchange", lambda _: pytest.fail("unexpected manager access"))
    with dashboard_http(monkeypatch, remote=True) as request:
        assert request("GET", local_inference.GET_PATH)[0] == 403
        assert request("POST", local_inference.ACTION_PATH, {"action": "load", "model": "Qwen4"})[0] == 403


def test_fresh_dashboard_does_not_contact_manager(monkeypatch):
    from dashboard import server

    monkeypatch.setattr(local_inference, "_exchange", lambda _: pytest.fail("unexpected manager access"))
    with dashboard_http(monkeypatch) as request:
        monkeypatch.setattr(server, "FRESH_MODE", True)
        monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: pytest.fail("unexpected legacy peer access"))
        unavailable = {"supported": False, "reason": "unsupported_runtime_mode"}
        assert request("GET", local_inference.GET_PATH) == (200, unavailable)
        assert request("POST", local_inference.ACTION_PATH,
                       {"action": "load", "model": "Qwen4"}) == (503, unavailable)
        assert request("POST", "/api/peer-relay/fixture" + local_inference.ACTION_PATH,
                       {"action": "load", "model": "Qwen4"}) == (503, unavailable)


def test_peer_controls_roundtrip_to_destination_dashboard(monkeypatch, tmp_path):
    from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
    from dashboard import provider_server as destination_dashboard
    from dashboard import server
    from test_peer_relay_bridge import _http_req, _make_bridge_stack, _teardown_bridge_stack

    install_offline_quotas(destination_dashboard, monkeypatch=monkeypatch)
    calls = []

    def exchange(payload):
        calls.append(payload)
        if payload["action"] == "status":
            return 200, {"supported": True, "phase": "idle", "models": [{"id": "fixture-model"}]}
        if payload["action"] == "unload":
            return 409, {"error": "model_in_use"}
        return 202, {"supported": True, "phase": "loading", "requested_model": payload["model"]}

    monkeypatch.setattr(destination_dashboard.local_inference, "_exchange", exchange)
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    destination = dashboard_http_fixture(destination_dashboard)
    worker = threading.Thread(target=destination.serve_forever, kwargs={"poll_interval": 0.01})
    worker.start()
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{destination.server_port}")
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(tmp_path / "no-mobile.json"))
    source_port = stack["dash_httpd"].server_port
    read_path = "/api/peer-relay/node-b" + local_inference.GET_PATH
    action_path = "/api/peer-relay/node-b" + local_inference.ACTION_PATH
    try:
        code, _, raw = _http_req(source_port, "GET", read_path)
        assert code == 200 and json.loads(raw)["models"] == [{"id": "fixture-model"}]
        payload = {"action": "load", "model": "fixture-model"}
        code, _, raw = _http_req(source_port, "POST", action_path, body=json.dumps(payload).encode())
        assert code == 202 and json.loads(raw)["phase"] == "loading"
        assert calls[-1] == payload
        code, _, raw = _http_req(source_port, "POST", action_path,
                                body=json.dumps({**payload, "action": "unload"}).encode())
        assert (code, json.loads(raw)) == (409, {"error": "model_in_use"})
        admitted = len(calls)
        assert _http_req(source_port, "GET", read_path + "?model=fixture-model")[0] == 404
        assert _http_req(source_port, "HEAD", read_path)[0] == 404
        assert _http_req(source_port, "POST", action_path, body=json.dumps({**payload, "command": "anything"}).encode())[0] == 400
        assert _http_req(source_port, "POST", action_path, body=json.dumps(payload).encode(),
                         headers={"Origin": "https://foreign.example"})[0] == 403
        with monkeypatch.context() as off_host:
            off_host.setattr(server, "_is_loopback_client", lambda _: False)
            assert _http_req(source_port, "GET", read_path)[0] == 403
        assert len(calls) == admitted
        assert stack["recorded"] == []  # Dedicated dashboard path, no mobile inference credential.
    finally:
        destination.shutdown()
        destination.server_close()
        worker.join(3)
        _teardown_bridge_stack(stack)
