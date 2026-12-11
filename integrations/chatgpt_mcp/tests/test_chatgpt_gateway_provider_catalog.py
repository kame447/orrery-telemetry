"""Provider discovery and exact approved selectors through the HTTP MCP gateway."""
import re

import pytest

from test_chatgpt_gateway_security import call, post, rpc
from test_chatgpt_gateway_spawn import SPAWN, preview, spawn_gateway


@pytest.fixture
def catalog(dashboard):
    def harness(name, default=True, available=True, efforts=None, default_effort=None):
        return {"id": name, "default": default, "available": available,
                "efforts": efforts, "default_effort": default_effort}

    dashboard.provider_catalog = [
        {"id": "gemini", "default_model": "gemini-4-neon-high",
         "models": ["gemini-4-neon-high", "gemini-4-neon-low", "gemini-pro-orchestrator-neon"],
         "model_efforts": {"gemini-4-neon-high": ["high", "low"], "gemini-4-neon-low": ["high", "low"],
                           "gemini-pro-orchestrator-neon": []},
         "effort_default": "high", "harnesses": [harness("antigravity")]},
        {"id": "deepseek", "default_model": "deepseek-flash",
         "models": [{"id": "deepseek-flash", "harnesses": [
             harness("dsh", efforts=["high", "low"], default_effort="high"),
             harness("hermes", default=False, efforts=["medium"])]}]},
        {"id": "gemma-local", "dynamic_models": True, "model_source": "server",
         "models": [{"id": "org/gemma:latest", "url_index": 0, "url_key": "a"*64,
                     "harnesses": [harness("dsh"), harness("hermes", available=False)]}]},
        {"id": "future-provider", "default_model": "future-model",
         "models": [{"id": "future-model", "harnesses": [harness("dsh")]}]},
    ]
    def spawn(payload):
        return 200, {"ok": True, "dry_run": payload.get("dry_run", False),
                     "provider": payload["provider"], "model": payload["model"],
                     "effort": payload.get("effort", ""), "child_name": payload["name"],
                     "pending": not payload.get("dry_run"), "worktree": payload["worktree"]}
    dashboard.spawn_hook = spawn
    return dashboard.provider_catalog


@pytest.mark.parametrize("arguments,expected", [
    ({"provider": "gemini"}, {"model": "gemini-4-neon-high", "effort": "high"}),
    ({"provider": "gemini", "model": "gemini-4-neon-high", "effort": "low"},
     {"model": "gemini-4-neon-low", "effort": "low"}),
    ({"provider": "gemini", "model": "gemini-pro-orchestrator-neon"}, {"model": "gemini-pro-orchestrator-neon"}),
    ({"provider": "deepseek"}, {"model": "deepseek-flash", "harness": "dsh", "effort": "high"}),
    ({"provider": "deepseek", "harness": "hermes", "effort": "medium"},
     {"model": "deepseek-flash", "harness": "hermes", "effort": "medium"}),
    ({"provider": "gemma-local", "model": "org/gemma:latest"},
     {"model": "org/gemma:latest", "harness": "dsh", "url_index": 0, "url_key": "a"*64}),
    ({"provider": "future-provider"}, {"model": "future-model", "harness": "dsh"}),
])
def test_catalog_launch_is_pinned(spawn_gateway, keys, dashboard, catalog, arguments, expected):
    config, _ = spawn_gateway
    token = keys.mint(scope=SPAWN)
    result = preview(config, token, **arguments)
    assert result["isError"] is False, result
    p = result["structuredContent"]
    assert p["launch"]["model"] == expected["model"]
    assert p["launch"]["provider"] == arguments["provider"]
    assert "url_key" not in p["launch"]
    dry = dashboard.posts(real_only=False)[0]
    assert all(dry[k] == v for k,v in expected.items())
    assert dashboard.posts() == []
    # A later catalog change must not silently resolve a new model or endpoint.
    dashboard.provider_catalog = []
    commit = call(config, token, "orrery_spawn_commit",
                  {"preview_id": p["preview_id"], "idempotency_key": "catalog-test-0001"})
    assert commit["isError"] is False, commit
    assert len(dashboard.posts()) == 1
    assert dashboard.posts()[0] == {k:v for k,v in dry.items() if k != "dry_run"}


@pytest.mark.parametrize("model,state,launchable", [
    ("org/gemma:latest", "loaded", True),
    ("local/example@q4_k_m", "available", True),
    ("local/" + "m" * 250, "available", True),
    ("org/gemma:latest", "unloaded", False),
], ids=["loaded", "quantized-id", "long-id", "unloaded"])
def test_local_catalog_status_preview_and_commit_use_exact_ids(
        spawn_gateway, keys, dashboard, catalog, model, state, launchable):
    config, _ = spawn_gateway
    token = keys.mint(scope=SPAWN)
    catalog[2]["models"][0].update(id=model, model_state=state)

    result = call(config, token, "orrery_status", {"include_spawn_catalog": True})["structuredContent"]
    rows = [provider for provider in result["spawn_providers"] if provider["id"] == "gemma-local"]
    if not launchable:
        assert rows == []
        refused = preview(config, token, provider="gemma-local", model=model)
        assert refused["isError"]
        assert dashboard.posts(real_only=False) == []
        return

    assert [entry["id"] for entry in rows[0]["models"]] == [model]
    assert "url_key" not in str(rows)
    _, _, reply = post(config, rpc("tools/list"), token=token)
    tool = next(item for item in reply["result"]["tools"] if item["name"] == "orrery_spawn_preview")
    assert re.fullmatch(tool["inputSchema"]["properties"]["model"]["pattern"], model)
    result = preview(config, token, provider="gemma-local", model=model)
    assert result["isError"] is False, result
    launch = result["structuredContent"]
    assert launch["launch"]["model"] == model and "url_key" not in launch["launch"]
    [dry_run] = dashboard.posts(real_only=False)
    assert dry_run["url_index"] == 0 and dry_run["url_key"] == "a" * 64
    assert dashboard.posts() == []

    commit = call(config, token, "orrery_spawn_commit",
                  {"preview_id": launch["preview_id"], "idempotency_key": "local-catalog-exact"})
    assert commit["isError"] is False, commit
    assert commit["structuredContent"]["launch"]["model"] == model
    assert dashboard.posts() == [{key: value for key, value in dry_run.items() if key != "dry_run"}]


@pytest.mark.parametrize("arguments", [
    {"provider": "unconfigured"},
    {"provider": "gemini", "model": "missing-model"},
    {"provider": "gemini", "effort": "max"},
    {"provider": "gemini", "model": "gemini-pro-orchestrator-neon", "effort": "high"},
    {"provider": "deepseek", "harness": "antigravity"},
    {"provider": "gemma-local"},
    {"provider": "gemma-local", "model": "org/gemma:latest", "harness": "hermes"},
    {"provider": "gemma-local", "model": "org/gemma:latest", "url_key": "b"*64},
    {"provider": "gemma-local", "model": "org/gemma:latest", "effort": "high"},
])
def test_invalid_catalog_launch_never_posts(spawn_gateway, keys, dashboard, catalog, arguments):
    config, _ = spawn_gateway
    r = preview(config, keys.mint(scope=SPAWN), **arguments)
    assert r["isError"] and r["structuredContent"]["error"]["code"] == "invalid_arguments"
    assert dashboard.posts(real_only=False) == []


def test_catalog_status_is_opt_in_and_redacts_connection_pin(spawn_gateway, keys, dashboard, catalog):
    config, _ = spawn_gateway
    token = keys.mint(scope=SPAWN)
    normal = call(config, token, "orrery_status", {})["structuredContent"]
    assert "spawn_providers" not in normal
    assert not any(path == "/api/spawn-names" for _, path, _ in dashboard.requests)
    status = call(config, token, "orrery_status", {"include_spawn_catalog": True})["structuredContent"]
    assert {p["id"] for p in status["spawn_providers"]} == {"gemini", "deepseek", "gemma-local", "future-provider"}
    assert "url_key" not in str(status) and "a"*64 not in str(status)
    read_only = call(config, keys.mint(scope="orrery.read"), "orrery_status",
                     {"include_spawn_catalog": True})["structuredContent"]
    assert read_only["spawn_providers"] == []


def test_local_approval_shows_harness_and_effort():
    from orrery_chatgpt_mcp.server import _describe

    shown = _describe({"summary": {"provider": "deepseek", "model": "deepseek-flash",
                                  "harness": "hermes", "effort": "medium"}}, full=True)
    assert "harness: hermes" in shown and "effort: medium" in shown


def test_ambiguous_local_model_is_refused(spawn_gateway, keys, dashboard, catalog):
    config, _ = spawn_gateway
    row = catalog[2]["models"][0]
    catalog[2]["models"].append({**row, "url_index": 1, "url_key": "b"*64})
    result = preview(config, keys.mint(scope=SPAWN), provider="gemma-local", model="org/gemma:latest")
    assert result["isError"]
    assert dashboard.posts(real_only=False) == []


def test_dashboard_model_substitution_is_refused(spawn_gateway, keys, dashboard, catalog):
    config, _ = spawn_gateway
    old = dashboard.spawn_hook
    def substitute(payload):
        status, body = old(payload)
        return status, {**body, "model": "gemini-4-neon-low"}
    dashboard.spawn_hook = substitute
    result = preview(config, keys.mint(scope=SPAWN), provider="gemini")
    assert result["structuredContent"]["error"]["code"] == "preview_rejected"
    assert dashboard.posts() == []
