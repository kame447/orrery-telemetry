"""External MCP classification joins a private operator record to a Mail ID."""

import json
import sqlite3
import sys
from types import ModuleType, SimpleNamespace

import pytest

from dashboard import external_mcp, graph_data, mobile_projection, server
from test_agent_lookup import PROJECT, _db, world


INSTANCE = "1" * 32
OTHER_INSTANCE = "2" * 32


def record(directory, name, *, project=1, instance=INSTANCE, agent=1):
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(json.dumps({
        "kind": "orrery-external-mcp-node-v1", "node_kind": "external_mcp",
        "scope_mode": "project", "mail_instance_id": instance,
        "project_id": project, "mail_agent_id": agent,
    }))
    path.chmod(0o600)
    return path


def test_roster_and_graph_preserve_mcp_id_separately_from_same_name_terminal(world, tmp_path, monkeypatch):
    db = tmp_path / "reader-test.sqlite3"
    _db(db, [
        ("LiveClaude", "orrery-daemon", "2026-10-02T00:00:00", "2026-10-03T00:00:00"),
        ("OtherDaemon", "orrery-daemon", "2026-10-02T00:00:00", None),
        ("LiveClaude", "claude-code", "2026-10-04T00:00:00", None),
        ("OtherProject", "orrery-daemon", "2026-10-02T00:00:00", None),
    ])
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            INSERT INTO mail_instances VALUES (1, '11111111111111111111111111111111');
            INSERT INTO projects VALUES (2, '/other');
            UPDATE agents SET project_id=2 WHERE id=4;
        UPDATE agents SET model='gpt-fixture' WHERE id=2;
        """)
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setitem(sys.modules, "graph_data", graph_data)
    monkeypatch.setattr(graph_data, "DB_PATH", str(db))
    monkeypatch.setattr(graph_data, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(server, "_GRAPH_CACHE", {})
    directory = tmp_path / "external-mcp"
    record(directory, "chatgpt-mcp")
    record(directory, "generic-mcp", agent=2)
    record(directory, "another-instance", instance=OTHER_INSTANCE, agent=2)
    record(directory, "another-project", project=2, agent=2)

    agents = server.build_agents(None)
    world["LiveClaude"].update(server_pid=10, pane_pid=11)
    batches = []

    def capture(_sessions, captures, variables):
        batches.append((captures, variables))
        return {}, {}

    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_legacy_tmux_consumer", lambda: SimpleNamespace(dashboard_observations=capture))
    graph = server.graph_payload(30, True)["nodes"]
    assert batches == [({"LiveClaude": ("-J", "-S", "-45")}, {})]
    lineage = graph_data.build_graph(lineage_only=True)
    providers = {1: "dot", 2: "muse", 3: "openai"}
    for row in lineage["nodes"]:
        row["provider"] = providers[row["_mail_agent_id"]]
    projected = graph_data.build_graph(lineage=lineage)["nodes"]
    assert {row["_mail_agent_id"]: row["provider"] for row in projected} == providers

    for result in (agents, graph):
        candidates = {row["mail_agent_id"]: row for row in result if row.get("node_kind")}
        assert set(candidates) == {1, 2}
        assert [(row["name"], row["mail_instance_id"], row["provider"], row["terminal"])
                for row in (candidates[1], candidates[2])] == [
            ("LiveClaude", INSTANCE, "openai", False),
            ("OtherDaemon", INSTANCE, "", False),
        ]
        terminal, = [row for row in result if row["name"] == "LiveClaude" and not row.get("node_kind")]
        assert terminal["provider"] == "anthropic"
        phone = mobile_projection.project_agents({"agents": result})
        phone_mcp = {row["mail_agent_id"]: row["provider"] for row in phone if row.get("node_kind")}
        assert phone_mcp == {1: "openai", 2: ""}
    assert external_mcp.load_bindings(directory, "project", INSTANCE, 1) == {1, 2}


def test_marker_scope_duplicate_and_permissions(tmp_path):
    directory = tmp_path / "external-mcp"
    path = record(directory, "approved", agent=5)
    record(directory, "other-project", agent=8, project=2)
    record(directory, "other-instance", agent=9, instance=OTHER_INSTANCE)
    assert external_mcp.load_bindings(directory, "project", INSTANCE, 1) == {5}
    record(directory, "duplicate", agent=5)
    assert external_mcp.load_bindings(directory, "project", INSTANCE, 1) == set()
    path.chmod(0o644)
    assert external_mcp.load_bindings(directory, "project", INSTANCE, 1) == {5}
    assert external_mcp.load_bindings(directory, "fresh", INSTANCE) == set()


def test_display_binding_requires_reserved_file_and_unique_valid_scope(tmp_path):
    directory = tmp_path / "external-mcp"
    gateway = record(directory, "chatgpt-mcp", agent=5)
    record(directory, "chatgpt-mcp-copy", agent=8)
    assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {
        5: "openai", 8: "",
    }

    record(directory, "duplicate", agent=5)
    assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {8: ""}
    gateway.chmod(0o644)
    assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {5: "", 8: ""}
    record(directory, "chatgpt-mcp", instance=OTHER_INSTANCE, agent=5)
    assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {5: "", 8: ""}


def test_old_mail_package_can_read_bindings_while_dashboard_supplies_the_brand(tmp_path, monkeypatch):
    directory = tmp_path / "external-mcp"
    record(directory, "chatgpt-mcp", agent=5)
    record(directory, "generic", agent=8)
    bundled = external_mcp._bundled_history_api()
    legacy = ModuleType("agentstack_mail.node_history")
    legacy.instance_id = bundled.instance_id
    legacy.load_bindings = bundled.load_bindings
    old_package = ModuleType("agentstack_mail")
    old_package.node_history = legacy
    external_mcp.history_api.cache_clear()
    try:
        monkeypatch.setitem(sys.modules, "agentstack_mail", old_package)
        monkeypatch.setitem(sys.modules, "agentstack_mail.node_history", legacy)
        assert external_mcp.history_api() is legacy
        assert external_mcp.load_bindings(directory, "project", INSTANCE, 1) == {5, 8}
        assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {5: "openai", 8: ""}
        monkeypatch.setattr(external_mcp, "_bundled_history_api", lambda: legacy)
        assert external_mcp.load_display_bindings(directory, "project", INSTANCE, 1) == {5: "", 8: ""}
    finally:
        external_mcp.history_api.cache_clear()


def test_mobile_keeps_reader_kind_without_reclassifying_project_feed():
    external = dict(name="SameName", node_kind="external_mcp", mail_agent_id=1,
                    mail_instance_id=INSTANCE, program="codex-cli", model="gpt-fixture")
    ordinary = dict(name="SameName")
    agents = mobile_projection.project_agents({"agents": [external, ordinary]})
    assert agents[0]["node_kind"] == "external_mcp"
    assert agents[0]["provider"] == ""
    assert mobile_projection.project_agent(dict(external, provider="openai"))["provider"] == "openai"
    assert mobile_projection.project_agent(dict(external, provider="anthropic"))["provider"] == "anthropic"
    assert "node_kind" not in agents[1]
    duplicated = mobile_projection.project_agents({"agents": [external, external]})
    assert all(a.get("node_kind") == "external_mcp" and "mail_agent_id" not in a for a in duplicated)
    store = mobile_projection.SnapshotStore(lambda _key: {"scope_mode": "project", "agents": [external, ordinary]})
    store._refresh("agents", mobile_projection.project_agents, 123)
    assert store._compose_instance() is None


@pytest.mark.parametrize(("kind", "kept"), [("external_mcp", "external_mcp"), ("unknown", None)])
def test_short_mobile_roster_keeps_only_the_registered_mcp_kind(kind, kept):
    full = dict(name="CopperFixture", node_kind=kind, running=False, terminal=False, mail_agent_id=1,
                mail_instance_id=INSTANCE, task_description="not for the phone")
    short = server._mobile_roster_row(full)
    assert short.get("node_kind") == kept
    assert "task_description" not in short
    assert mobile_projection.project_agents({"agents": [short]}) == mobile_projection.project_agents({"agents": [full]})
