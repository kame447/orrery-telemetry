"""External MCP classification joins a private operator record to a Mail ID."""

import json
import sqlite3
import sys
from types import SimpleNamespace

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
        """)
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setitem(sys.modules, "graph_data", graph_data)
    monkeypatch.setattr(graph_data, "DB_PATH", str(db))
    monkeypatch.setattr(graph_data, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(server, "_GRAPH_CACHE", {})
    directory = tmp_path / "external-mcp"
    record(directory, "approved")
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
    for result in (agents, graph):
        candidates = [row for row in result if row.get("node_kind")]
        assert [(row["name"], row["mail_instance_id"], row["mail_agent_id"]) for row in candidates] == [
            ("LiveClaude", INSTANCE, 1)
        ]
        assert candidates[0]["terminal"] is False
        assert len([row for row in result if row["name"] == "LiveClaude"]) == 2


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


def test_mobile_keeps_reader_kind_without_reclassifying_project_feed():
    external = dict(name="SameName", node_kind="external_mcp", mail_agent_id=1, mail_instance_id=INSTANCE)
    ordinary = dict(name="SameName")
    agents = mobile_projection.project_agents({"agents": [external, ordinary]})
    assert agents[0]["node_kind"] == "external_mcp"
    assert "node_kind" not in agents[1]
    duplicated = mobile_projection.project_agents({"agents": [external, external]})
    assert all(a.get("node_kind") == "external_mcp" and "mail_agent_id" not in a for a in duplicated)
    store = mobile_projection.SnapshotStore(lambda _key: {"scope_mode": "project", "agents": [external, ordinary]})
    store._refresh("agents", mobile_projection.project_agents, 123)
    assert store._compose_instance() is None
