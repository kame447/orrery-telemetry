"""Security boundary of the ChatGPT-facing gateway, over real HTTP."""
from __future__ import annotations

import http.client
import json
import logging
import os
import stat

import pytest

from chatgpt_gateway_support import ISSUER, OPERATOR, RESOURCE  # noqa: F401
from orrery_chatgpt_mcp.tools import project_agent


def post(config, body, *, token=None, headers=None, raw=None, path=None):
    conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
    data = raw if raw is not None else json.dumps(body).encode()
    h = {"Host": f"127.0.0.1:{config.port}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    conn.request("POST", path or config.mcp_path, body=data, headers=h)
    resp = conn.getresponse()
    text = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), (json.loads(text) if text else None)


def get(config, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
    h = {"Host": f"127.0.0.1:{config.port}"}
    h.update(headers or {})
    conn.request("GET", path, headers=h)
    resp = conn.getresponse()
    text = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), (json.loads(text) if text else None)


def rpc(method, params=None, id=1):
    msg = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def call(config, token, tool, args=None, id=1):
    status, _, body = post(config, rpc("tools/call", {"name": tool, "arguments": args or {}}, id), token=token)
    assert status == 200, body
    return body["result"]


# -- authentication ----------------------------------------------------------

def test_unauthenticated_initialize_gets_oauth_challenge(make_gateway):
    config, _ = make_gateway()
    status, headers, body = post(config, rpc("initialize", {"protocolVersion": "2025-06-18"}))
    assert status == 401
    challenge = headers["WWW-Authenticate"]
    assert challenge.startswith("Bearer ")
    assert 'resource_metadata="https://orrery.example.test/.well-known/oauth-protected-resource/mcp"' in challenge
    assert "result" not in (body or {})


def test_protected_resource_metadata_is_public_and_exact(make_gateway):
    config, _ = make_gateway()
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        status, _, body = get(config, path)
        assert status == 200
        assert body["resource"] == RESOURCE
        assert body["authorization_servers"] == [ISSUER]
        assert set(body["scopes_supported"]) == {"orrery.read", "orrery.spawn", "orrery.message"}


@pytest.mark.parametrize("case", ["forged", "wrong_aud", "wrong_iss", "expired", "too_long", "future_iat", "unknown_kid", "malformed", "basic"])
def test_bad_tokens_are_rejected(make_gateway, keys, case):
    config, _ = make_gateway()
    token = {
        "forged": lambda: keys.mint(key=keys.other),
        "wrong_aud": lambda: keys.mint(aud="https://other.example.test/mcp"),
        "wrong_iss": lambda: keys.mint(iss="https://evil.example.test/"),
        "expired": lambda: keys.mint(iat_offset=-4000, lifetime=600),
        "too_long": lambda: keys.mint(lifetime=30 * 24 * 3600),
        "future_iat": lambda: keys.mint(iat_offset=3600),
        "unknown_kid": lambda: keys.mint(kid="k2"),
        "malformed": lambda: "not.a.jwt",
        "basic": lambda: None,
    }[case]()
    headers = {"Authorization": "Basic dXNlcjpwYXNz"} if case == "basic" else None
    status, hdrs, body = post(config, rpc("tools/list"), token=token, headers=headers)
    assert status == 401, (case, body)
    assert "WWW-Authenticate" in hdrs
    assert "result" not in body


def test_alg_none_and_hmac_confusion_are_rejected(make_gateway, keys):
    import jwt as pyjwt
    from cryptography.hazmat.primitives import serialization

    config, _ = make_gateway()
    none_token = pyjwt.encode({"sub": OPERATOR, "aud": RESOURCE, "iss": ISSUER, "iat": 1, "exp": 2**31, "scope": "orrery.read"},
                              None, algorithm="none", headers={"kid": "k1"})
    pem = keys.private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    import hmac, hashlib, base64  # noqa: E401

    def b64(b):
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "HS256", "kid": "k1", "typ": "JWT"}).encode())
    payload = b64(json.dumps({"sub": OPERATOR, "aud": RESOURCE, "iss": ISSUER, "iat": 1, "exp": 2**31, "scope": "orrery.read"}).encode())
    sig = b64(hmac.new(pem, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    for token in (none_token, f"{header}.{payload}.{sig}"):
        status, _, _ = post(config, rpc("tools/list"), token=token)
        assert status == 401


def test_unlisted_subject_and_missing_scope_are_forbidden(make_gateway, keys):
    config, _ = make_gateway()
    status, hdrs, _ = post(config, rpc("tools/list"), token=keys.mint(sub="user|someone-else"))
    assert status == 403
    status, hdrs, _ = post(config, rpc("tools/list"), token=keys.mint(scope="openid email"))
    assert status == 403
    assert 'error="insufficient_scope"' in hdrs["WWW-Authenticate"]


def test_mail_owner_style_token_is_not_accepted(make_gateway):
    config, _ = make_gateway()
    status, _, _ = post(config, rpc("tools/list"), token="a" * 43)
    assert status == 401


# -- transport admission -----------------------------------------------------

def test_dns_rebinding_host_and_cross_origin_are_refused(make_gateway, keys):
    config, _ = make_gateway()
    token = keys.mint()
    status, _, _ = post(config, rpc("tools/list"), token=token, headers={"Host": "evil.example:80"})
    assert status == 403
    status, _, _ = post(config, rpc("tools/list"), token=token, headers={"Origin": "https://evil.example"})
    assert status == 403
    status, _, _ = get(config, "/.well-known/oauth-protected-resource", {"Host": "attacker.test"})
    assert status == 403
    # The public resource host is accepted (reverse proxy / tunnel forwarding).
    status, _, _ = post(config, rpc("tools/list"), token=token, headers={"Host": "orrery.example.test"})
    assert status == 200


@pytest.mark.parametrize("length", [64 * 1024 + 1, 70 * 1024 + 2, 2**32])
def test_oversized_body_is_refused_before_upload(make_gateway, keys, dashboard, length):
    config, _ = make_gateway()
    # Send only headers: an early refusal can reset a simultaneous body upload
    # on macOS. The server must reject the length without waiting for any body.
    status, headers, body = post(
        config, None, token=keys.mint(), raw=b"",
        headers={"Content-Length": str(length)},
    )
    assert status == 413
    assert headers["Connection"] == "close"
    assert body == {"error": "payload_too_large"}
    assert dashboard.requests == []


def test_body_at_limit_is_accepted(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    payload = json.dumps(rpc("ping")).encode()
    status, _, body = post(config, None, token=keys.mint(), raw=payload.ljust(64 * 1024, b" "))
    assert status == 200
    assert body == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert dashboard.requests == []


def test_batches_and_protocol_versions(make_gateway, keys):
    config, _ = make_gateway()
    token = keys.mint()
    status, _, body = post(config, [rpc("ping"), rpc("ping", id=2)], token=token)
    assert body["error"]["code"] == -32600
    status, _, _ = post(config, rpc("ping"), token=token, headers={"MCP-Protocol-Version": "1999-01-01"})
    assert status == 400
    status, _, body = post(config, rpc("resources/read", {"uri": "file:///etc/passwd"}), token=token)
    assert body["error"]["code"] == -32601
    status, _, body = post(config, {"jsonrpc": "2.0", "method": "notifications/initialized"}, token=token)
    assert status == 202 and body is None
    status, _, body = post(config, None, token=token, raw=b"{not json")
    assert status == 400 and body["error"]["code"] == -32700
    status, _, _ = post(config, rpc("ping"), token=token, headers={"Content-Type": "text/plain"})
    assert status == 415



@pytest.mark.parametrize("request_id", ["openai-mcp-discover", 0])
def test_unsupported_protocol_preserves_id_and_allows_legacy_fallback(
    make_gateway, keys, dashboard, request_id,
):
    config, _ = make_gateway()
    token = keys.mint()
    status, _, body = post(
        config, rpc("server/discover", id=request_id), token=token,
        headers={"MCP-Protocol-Version": "2026-07-28"},
    )
    assert status == 400
    assert body["id"] == request_id
    assert body["error"]["code"] == -32600

    for headers in ({}, {"MCP-Protocol-Version": "2025-11-25"}):
        status, _, body = post(
            config, rpc("server/discover", id=request_id), token=token, headers=headers,
        )
        assert status == 200
        assert body["id"] == request_id
        assert body["error"]["code"] == -32601

    status, _, body = post(
        config, rpc("initialize", {"protocolVersion": "2025-11-25"}), token=token,
    )
    assert status == 200
    assert body["result"]["protocolVersion"] == "2025-11-25"
    status, _, body = post(
        config, rpc("tools/list"), token=token,
        headers={"MCP-Protocol-Version": "2025-11-25"},
    )
    assert status == 200
    assert {tool["name"] for tool in body["result"]["tools"]} == {
        "orrery_status", "orrery_list_agents", "orrery_get_agent", "orrery_spawn_status",
    }
    assert dashboard.requests == []


def test_unsupported_protocol_rejects_invalid_envelopes_and_keeps_auth_first(make_gateway, keys):
    config, _ = make_gateway()
    token = keys.mint()
    headers = {"MCP-Protocol-Version": "2026-07-28"}
    invalid = [rpc("server/discover", id=value) for value in (True, None, 1.5, [], {})]
    invalid.extend([
        [rpc("server/discover")],
        {"jsonrpc": "1.0", "method": "server/discover", "id": "wrong-version"},
        {"jsonrpc": "2.0", "method": 3, "id": "wrong-method"},
        {"jsonrpc": "2.0", "result": {}, "id": "response"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ])
    for message in invalid:
        status, _, body = post(config, message, token=token, headers=headers)
        assert status == 400
        assert body["id"] is None
        assert body["error"]["code"] == -32600
    for raw in (b"{", b"\xff"):
        status, _, body = post(config, None, token=token, headers=headers, raw=raw)
        assert status == 400
        assert body["id"] is None
        assert body["error"]["code"] == -32700
    assert post(config, None, headers=headers, raw=b"{")[0] == 401


def test_unsupported_protocol_does_not_dispatch_write_tools(make_gateway, keys, dashboard, tmp_path):
    config, _ = make_gateway(spawn_enabled=True, spawn_dirs={"fixture": str(tmp_path)})
    message = rpc("tools/call", {
        "name": "orrery_spawn_preview",
        "arguments": {"task": "isolated fixture", "directory": "fixture", "name": "ProtocolProbe"},
    }, id="write-probe")
    status, _, body = post(
        config, message, token=keys.mint(scope="orrery.read orrery.spawn"),
        headers={"MCP-Protocol-Version": "2026-07-28"},
    )
    assert status == 400
    assert body["id"] == "write-probe"
    assert body["error"]["code"] == -32600
    assert dashboard.requests == []


def test_get_on_mcp_is_405_and_unknown_paths_404(make_gateway, keys):
    config, _ = make_gateway()
    assert get(config, "/mcp")[0] == 405
    assert get(config, "/api/agents")[0] == 404
    status, _, _ = post(config, rpc("ping"), token=keys.mint(), path="/api/spawn")
    assert status == 404


def test_rate_limit_per_subject(make_gateway, keys):
    config, _ = make_gateway(rate_per_minute=3)
    token = keys.mint()
    codes = [post(config, rpc("ping"), token=token)[0] for _ in range(5)]
    assert codes[:3] == [200, 200, 200]
    assert 429 in codes[3:]


def test_tokens_never_reach_logs(make_gateway, keys, caplog):
    config, _ = make_gateway()
    token = keys.mint(sub="user|nobody")
    with caplog.at_level(logging.DEBUG, logger="orrery_chatgpt_mcp"):
        post(config, rpc("tools/list"), token=token)
        call(config, keys.mint(), "orrery_status")
    assert token not in caplog.text
    assert token.split(".")[1] not in caplog.text


# -- tool surface ------------------------------------------------------------

def test_read_tools_and_spawn_hidden_when_disabled(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    token = keys.mint()
    status, _, body = post(config, rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}), token=token)
    assert body["result"]["protocolVersion"] == "2025-06-18"
    _, _, body = post(config, rpc("tools/list"), token=token)
    names = {t["name"] for t in body["result"]["tools"]}
    assert names == {"orrery_status", "orrery_list_agents", "orrery_get_agent", "orrery_spawn_status"}
    for tool in body["result"]["tools"]:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["securitySchemes"] == [{"type": "oauth2", "scopes": ["orrery.read"]}]
    result = call(config, keys.mint(scope="orrery.read orrery.spawn"), "orrery_spawn_commit", {"preview_id": "x" * 30, "idempotency_key": "abcdefgh"})
    assert result["isError"] and result["structuredContent"]["error"]["code"] == "unknown_tool"
    assert dashboard.posts(real_only=False) == []


def test_agent_projection_drops_internal_fields(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    next(a for a in dashboard.agents if a["name"] == "WindyFermi")["deliv"] = 3
    result = call(config, keys.mint(), "orrery_list_agents", {"running_only": False})
    agents = result["structuredContent"]["agents"]
    assert [a["name"] for a in agents] == ["WindyFermi", "IdleBohr"]  # terminals excluded
    blob = json.dumps(result)
    for leaked in ("secret-flag", "pane title", "transcript", "/Users/x", "internal"):
        assert leaked not in blob
    # Dashboard "deliv" counts deliverable logs, not undelivered Mail.
    assert agents[0]["deliverables_count"] == 3
    assert "pending_deliveries" not in agents[0]
    idle = agents[1]
    assert idle["activity"] is None  # unknown values stay unknown
    assert len(idle["task"]) <= 301
    assert "untrusted" in result["structuredContent"]["note"]
    running = call(config, keys.mint(), "orrery_list_agents")["structuredContent"]["agents"]
    assert [a["name"] for a in running] == ["WindyFermi"]


@pytest.mark.parametrize("task", [
    "Claude session in /home/example/private-project",
    "Codex session in /Users/example/日本語 の 場所/private-project",
    "Agent session in /srv/private-project",
    r"Claude session in C:\Users\example\private-project",
])
def test_registration_boilerplate_is_not_a_task(task):
    assert project_agent({"name": "A", "task": task})["task"] is None


@pytest.mark.parametrize("cli", ["Claude", "Codex", "Agent"])
@pytest.mark.parametrize("folder", [" .", " /", " ", "", " ..", " ./"])
def test_registration_boilerplate_without_a_named_folder_is_not_a_task(cli, folder):
    # The bootstraps default the folder to "."
    assert project_agent({"name": "A", "task": f"{cli} session in{folder}"})["task"] is None


@pytest.mark.parametrize("path", [
    "/Users/example/private-project",
    "/Users/example/My Private Folder/private-project",
    "/Users/example/秘密 の 場所/private-project",
    "/users/example/private-project",
    "/data/private-project",
    "/private-project",
    "//server/private-project",
    "~/private-project",
    "~example/private-project",
    "$HOME/private-project",
    "${HOME}/private-project",
    "%USERPROFILE%\\private-project",
    "file:///Users/example/private-project",
    "FILE:/data/private-project",
    "file://localhost/data/private-project",
    r"C:\Users\example\private-project",
    "c:/work/private-project",
    "C:¥Users¥example¥private-project",
    r"\\server\share\private-project",
    r"\\?\C:\private-project",
    "%2FUsers%2Fexample%2Fprivate-project",
    "vscode://file/Users/example/private-project",
    "http://127.0.0.1:8770/?dir=/data/private-project",
    "https://example.com/open?dir=%2Fdata%2Fprivate-project",
    "https:///data/private-project",
])
@pytest.mark.parametrize("before", ["Fix ", "修正する場所は", "cwd=", "dir: ", "(", "「", "`", '"', "done.", "https://example.com/a "])
def test_local_paths_in_a_task_are_hidden(before, path):
    task = project_agent({"name": "A", "task": f"{before}{path} secret tail\nnext line"})["task"]
    # Where an unquoted path with spaces ends is unknowable, so the line goes with it.
    assert task == f"{before}[path]\nnext line"


@pytest.mark.parametrize("task", [
    "README を更新",
    "work / wait の表示を直す",
    "日本語/英語の文書、受領/処理中/完了",
    "Fix src/app/main.py and docs/api.md",
    "Update ./README.md and ../docs/api.md",
    "feat/branch-name, kame447/orrery#61, 3/5, and/or",
    "https://github.com/example/repo/pull/12 を確認",
    "http://127.0.0.1:8770/api/agents を読む",
    "約~5分、10:30 開始, 50% done",
    "Look at the Claude session in CI",
    "Claude session in CI stops early",
    "Codex session in .github is slow",
])
def test_tasks_without_local_paths_are_unchanged(task):
    assert project_agent({"name": "A", "task": task})["task"] == task


def test_paths_are_hidden_before_clipping_and_null_removal():
    task = project_agent({"name": "A", "task": "x" * 290 + " /Users/example/private-project"})["task"]
    assert task == "x" * 290 + " [path]"
    assert project_agent({"name": "A", "task": "cwd\x00/\x00Users/example/p"})["task"] == "cwd[path]"


def test_other_agent_text_fields_hide_paths():
    path = "/Users/example/models/private.gguf"
    agent = project_agent({key: path for key in (
        "name", "category", "provider", "program", "model_raw", "work_disp", "resume_capability")}
        | {"provider_stall": {"kind": path}})
    assert "/Users" not in json.dumps(agent) and "private" not in json.dumps(agent)
    for model in ("claude-opus-5-6[1m]", "org/model-7b:q4", "hf.co/org/model"):
        assert project_agent({"name": "A", "model_raw": model})["model"] == model


def test_agent_list_and_lookup_hide_task_paths(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    dashboard.agents[0]["task"] = "Claude session in /Users/x/private-project"
    dashboard.agents[1]["task"] = "Fix the parser in /Users/x/private-project"
    listed = call(config, keys.mint(), "orrery_list_agents", {"running_only": False})
    assert [a["task"] for a in listed["structuredContent"]["agents"]] == [None, "Fix the parser in [path]"]
    for name, task in (("WindyFermi", None), ("IdleBohr", "Fix the parser in [path]")):
        result = call(config, keys.mint(), "orrery_get_agent", {"name": name})
        assert result["structuredContent"]["agent"]["task"] == task
        assert "/Users/x" not in json.dumps(result)
    assert "/Users/x" not in json.dumps(listed)


def test_agent_list_and_lookup_return_only_the_role_and_its_time(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    dashboard.agents[0]["annot"] = {"role": "review /Users/x/private-project", "role_updated_at": 1000,
                                    "group": "secret-group", "task": "secret-override"}
    dashboard.agents[1]["annot"] = {"role": "builder", "group": ""}  # saved before times were kept
    listed = call(config, keys.mint(), "orrery_list_agents", {"running_only": False})
    assert [(a["role"], a["role_updated_at"]) for a in listed["structuredContent"]["agents"]] == [
        ("review [path]", 1000), ("builder", None)]
    one = call(config, keys.mint(), "orrery_get_agent", {"name": "WindyFermi"})
    assert one["structuredContent"]["agent"]["role"] == "review [path]"
    assert one["structuredContent"]["agent"]["role_updated_at"] == 1000
    blob = json.dumps([listed, one])
    for leaked in ("/Users/x", "secret-group", "secret-override"):
        assert leaked not in blob


@pytest.mark.parametrize("annot", [None, {}, {"role": "", "role_updated_at": 1000}, {"task": "only a task"}])
def test_agent_without_a_role_has_no_role_time(annot):
    agent = project_agent({"name": "A", "annot": annot})
    assert agent["role"] is None and agent["role_updated_at"] is None


def test_role_stays_within_40_characters_after_hiding_a_path():
    role = project_agent({"name": "A", "annot": {"role": "x" * 35 + " /tmp"}})["role"]
    assert role == "x" * 35 + " [pat"


def test_agent_list_includes_history_only_when_requested(make_gateway, keys, dashboard):
    dashboard.agents.extend([
        {"name": "FinishedCurie", "category": "finished", "running": False, "last_active": 90},
        {"name": "GoneBohr", "category": "gone", "running": False, "last_active": 80},
        {"name": "RetiredEuler", "category": "retired", "running": False, "retired": True, "last_active": 70},
        {"name": "UnknownShell", "category": "terminal", "running": False, "last_active": 60},
    ])
    config, _ = make_gateway()
    token = keys.mint()
    history = call(config, token, "orrery_list_agents", {"running_only": False})["structuredContent"]
    assert history["count"] == 5
    assert [a["name"] for a in history["agents"]] == [
        "WindyFermi", "FinishedCurie", "GoneBohr", "RetiredEuler", "IdleBohr",
    ]
    assert history["agents"][3]["retired"] is True
    live = call(config, token, "orrery_list_agents", {"running_only": True})["structuredContent"]
    assert live["count"] == 1
    assert [a["name"] for a in live["agents"]] == ["WindyFermi"]
    default = call(config, token, "orrery_list_agents")["structuredContent"]
    assert default["agents"] == live["agents"]
    assert dashboard.posts(real_only=False) == []


def test_get_agent_validates_name(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    token = keys.mint()
    assert call(config, token, "orrery_get_agent", {"name": "WindyFermi"})["structuredContent"]["agent"]["model"] == "gpt-5.6-sol"
    for bad in ("../etc", "Windy;rm -rf /", "-a", "WindyFermi&name=x", "a" * 65):
        r = call(config, token, "orrery_get_agent", {"name": bad})
        assert r["isError"] and r["structuredContent"]["error"]["code"] == "invalid_arguments"
    r = call(config, token, "orrery_get_agent", {"name": "WindyFermi", "path": "/api/kill"})
    assert r["isError"]
    assert all(p.startswith("/api/agents") for m, p, _ in dashboard.requests if m == "GET")


def test_dashboard_down_is_reported_not_faked(make_gateway, keys):
    from chatgpt_gateway_support import free_port

    config, _ = make_gateway(dashboard_url=f"http://127.0.0.1:{free_port()}")
    token = keys.mint()
    status = call(config, token, "orrery_status")["structuredContent"]
    assert status["dashboard"]["reachable"] is False
    r = call(config, token, "orrery_list_agents")
    assert r["isError"] and r["structuredContent"]["error"]["code"] == "dashboard_unavailable"


def test_malformed_dashboard_answer_is_an_error(make_gateway, keys, dashboard):
    config, _ = make_gateway()
    dashboard.spawn_mode = "garbage-agents"
    r = call(config, keys.mint(), "orrery_list_agents")
    assert r["isError"] and r["structuredContent"]["error"]["code"] == "dashboard_unavailable"


def test_status_reports_no_messaging_capability(make_gateway, keys):
    config, _ = make_gateway()
    caps = call(config, keys.mint(), "orrery_status")["structuredContent"]["capabilities"]
    assert caps["message_existing_agent"] is False
    assert caps["spawn"] is False


# -- configuration -----------------------------------------------------------

@pytest.mark.parametrize("override,needle", [
    ({"bind_host": "0.0.0.0"}, "loopback"),
    ({"bind_host": "192.168.1.5"}, "loopback"),
    ({"dashboard_url": "http://10.0.0.2:8770"}, "dashboard"),
    ({"dashboard_url": "http://127.0.0.1:8770/api"}, "dashboard"),
    ({"allowed_subjects": frozenset()}, "SUBJECTS"),
    ({"algorithms": frozenset({"HS256"})}, "algorithms"),
    ({"spawn_enabled": True}, "SPAWN_DIRS"),
    ({"spawn_enabled": True, "spawn_dirs": {"Bad Alias": "/tmp"}}, "alias"),
    ({"spawn_enabled": True, "spawn_dirs": {"proj": "relative/path"}}, "absolute"),
])
def test_config_refuses_unsafe_settings(keys, override, needle):
    from orrery_chatgpt_mcp.config import ConfigError, GatewayConfig

    cfg = dict(auth_mode="oauth", resource=RESOURCE, issuer=ISSUER, allowed_subjects=frozenset({OPERATOR}), jwks_file=keys.jwks_file)
    cfg.update(override)
    with pytest.raises(ConfigError, match=needle):
        GatewayConfig(**cfg).validate()


def test_from_env_requires_auth_settings(keys):
    from orrery_chatgpt_mcp.config import ConfigError, GatewayConfig

    with pytest.raises(ConfigError, match="ORRERY_MCP_RESOURCE"):
        GatewayConfig.from_env({"ORRERY_MCP_AUTH": "oauth"})
    with pytest.raises(ConfigError, match="https"):
        GatewayConfig.from_env({"ORRERY_MCP_AUTH": "oauth", "ORRERY_MCP_RESOURCE": "http://orrery.example.test/mcp", "ORRERY_MCP_ISSUER": ISSUER,
                                "ORRERY_MCP_ALLOWED_SUBJECTS": OPERATOR, "ORRERY_MCP_JWKS_FILE": str(keys.jwks_file)})
    cfg = GatewayConfig.from_env({"ORRERY_MCP_AUTH": "oauth", "ORRERY_MCP_RESOURCE": RESOURCE, "ORRERY_MCP_ISSUER": ISSUER, "ORRERY_MCP_ALLOWED_SUBJECTS": OPERATOR,
                                  "ORRERY_MCP_JWKS_FILE": str(keys.jwks_file), "ORRERY_MCP_ENABLE_SPAWN": "1",
                                  "ORRERY_MCP_SPAWN_DIRS": "notes=/Users/x/notes", "AGENTSTACK_HOME": "/nonexistent-home"})
    assert cfg.spawn_dirs == {"notes": "/Users/x/notes"}
    assert str(cfg.state_dir) == "/nonexistent-home/runtime/chatgpt-mcp"
    assert cfg.spawn_enabled and cfg.bind_host == "127.0.0.1"


def test_main_refuses_to_start_without_config(monkeypatch, capsys):
    from orrery_chatgpt_mcp.server import main

    for k in list(os.environ):
        if k.startswith("ORRERY_MCP_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", "/nonexistent-orrery-state")
    assert main([]) == 2
    assert "refusing to start" in capsys.readouterr().err


def test_ledger_permissions(make_gateway, keys, tmp_path):
    config, _ = make_gateway(spawn_enabled=True, spawn_approval="chat", spawn_dirs={"proj": str(tmp_path)})
    token = keys.mint(scope="orrery.read orrery.spawn")
    pid = call(config, token, "orrery_spawn_preview", {"task": "t", "directory": "proj"})["structuredContent"]["preview_id"]
    call(config, token, "orrery_spawn_commit", {"preview_id": pid, "idempotency_key": "key-00000001"})
    ledger = config.state_dir / "spawn-ledger.json"
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
    assert stat.S_IMODE(config.state_dir.stat().st_mode) == 0o700
    text = ledger.read_text()
    assert token not in text and pid not in text and "key-00000001" not in text

def test_stalled_activity_is_preserved_without_transcript_or_reason(make_gateway, keys, dashboard):
    dashboard.agents[0].update(act_state="stalled", stall_reason="private-reason-marker",
                               transcript_path="/private/transcript-marker")
    config, _ = make_gateway()
    result = call(config, keys.mint(), "orrery_list_agents")
    assert result["structuredContent"]["agents"][0]["activity"] == "stalled"
    assert "private-reason-marker" not in json.dumps(result)
    assert "/private/transcript-marker" not in json.dumps(result)


def test_display_only_child_excluded_from_history(make_gateway, keys, dashboard):
    dashboard.agents.extend([
        {"name": "LocalChildRecord", "category": "gone", "running": False,
         "display_only": True, "mail_linked": False, "resume_capability": "legacy_state_incomplete"},
        {"name": "RegisteredChild", "category": "gone", "running": False,
         "display_only": False, "mail_linked": True},
    ])
    config, _ = make_gateway()
    token = keys.mint()
    data = call(config, token, "orrery_list_agents", {"running_only": False})["structuredContent"]
    assert data["count"] == 3
    assert {a["name"] for a in data["agents"]} == {"WindyFermi", "IdleBohr", "RegisteredChild"}
    assert dashboard.posts(real_only=False) == []


def test_display_only_child_cannot_be_read_as_agent(make_gateway, keys, dashboard):
    dashboard.agents.extend([
        {"name": "LocalChildRecord", "category": "gone", "running": False,
         "display_only": True, "mail_linked": False},
        {"name": "RegisteredChild", "category": "gone", "running": False,
         "display_only": False, "mail_linked": True},
    ])
    config, _ = make_gateway()
    token = keys.mint()
    result = call(config, token, "orrery_get_agent", {"name": "LocalChildRecord"})
    assert result["isError"] and result["structuredContent"]["error"]["code"] == "not_found"
    result = call(config, token, "orrery_get_agent", {"name": "RegisteredChild"})
    assert result["structuredContent"]["agent"]["name"] == "RegisteredChild"
    assert dashboard.posts(real_only=False) == []



def _instance_roster(dashboard):
    instance = "8a4c1f43-6a43-4f2e-9a39-0f6c2b0a7d11"
    dashboard.roster_scope = {"scope_mode": "instance", "mail_instance_id": instance}
    dashboard.version_scope = dict(dashboard.roster_scope)
    dashboard.agents = [
        {"name": "WindyFermi", "category": "agent", "mail_instance_id": instance,
         "mail_agent_id": 7, "running": True, "observation": {"state": "observed"}},
        {"name": "IdleBohr", "category": "agent", "mail_instance_id": instance,
         "mail_agent_id": 8, "running": True, "observation": {"state": "unknown"}},
        {"name": "DisplayOnly", "category": "gone", "display_only": True},
    ]
    return instance


def test_full_gateway_reads_instance_identity_without_project_key(make_gateway, keys, dashboard):
    instance = _instance_roster(dashboard)
    config, _ = make_gateway()
    token = keys.mint()
    result = call(config, token, "orrery_list_agents", {"running_only": False})["structuredContent"]
    assert result["scope_mode"] == "instance" and result["mail_instance_id"] == instance
    assert result["count"] == 2
    agents = {a["name"]: a for a in result["agents"]}
    assert agents["WindyFermi"]["mail_agent_id"] == 7
    assert agents["IdleBohr"]["running"] is None
    running = call(config, token, "orrery_list_agents")["structuredContent"]
    assert [a["name"] for a in running["agents"]] == ["WindyFermi"]
    exact = call(config, token, "orrery_get_agent",
                 {"mail_instance_id": instance, "mail_agent_id": 8})["structuredContent"]
    assert exact["agent"]["name"] == "IdleBohr"
    stale_name = call(config, token, "orrery_get_agent",
                      {"name": "WindyFermi", "mail_instance_id": instance, "mail_agent_id": 8})
    assert stale_name["isError"]
    status = call(config, token, "orrery_status")["structuredContent"]
    assert status["dashboard"]["scope_mode"] == "instance"
    assert status["capabilities"]["instance_message_supported"] is False
    assert dashboard.posts(real_only=False) == []


@pytest.mark.parametrize("corruption", ["duplicate", "foreign_instance", "boolean_id", "missing_observation"])
def test_full_gateway_rejects_unverified_instance_identity(make_gateway, keys, dashboard, corruption):
    _instance_roster(dashboard)
    if corruption == "duplicate":
        dashboard.agents[1]["mail_agent_id"] = 7
    elif corruption == "foreign_instance":
        dashboard.agents[1]["mail_instance_id"] = "8a4c1f43-6a43-4f2e-9a39-0f6c2b0a7d12"
    elif corruption == "boolean_id":
        dashboard.agents[1]["mail_agent_id"] = True
    else:
        del dashboard.agents[1]["observation"]
    config, _ = make_gateway()
    result = call(config, keys.mint(), "orrery_list_agents")
    assert result["isError"] and result["structuredContent"]["error"]["code"] == "dashboard_unavailable"
