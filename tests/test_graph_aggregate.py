"""Exercise a writer-maintained summary without modifying an installed Mail DB."""
import sqlite3

import pytest

from dashboard import graph_aggregate as aggregate, graph_data
from test_graph_timestamp_compat import _make_db, PROJECT


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = _make_db(tmp_path / "mail.sqlite3", "mixed", retired_at=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        ALTER TABLE message_recipients RENAME TO old_recipients;
        CREATE TABLE message_recipients(message_id INTEGER, agent_id INTEGER,
            kind TEXT, read_ts TEXT, PRIMARY KEY(message_id,agent_id));
        INSERT INTO message_recipients(message_id,agent_id,kind)
            SELECT message_id,agent_id,kind FROM old_recipients;
        DROP TABLE old_recipients;
    """)
    monkeypatch.setattr(graph_data, "DB_PATH", str(path))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(graph_data, "_live_parents", lambda *_: {})
    monkeypatch.setattr(graph_data, "_recorded_parents", lambda *_: {"Parent": "", "Child": "Parent"})
    try:
        yield con, path
    finally:
        con.close()


def project(path, mode):
    reader = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return graph_data.build_graph(connection=reader, **mode)
    finally:
        reader.close()


def compare(path, monkeypatch):
    for mode in ({}, {"compact": True}, {"lineage_only": True}):
        actual = project(path, mode)
        with monkeypatch.context() as patch:
            patch.setattr(aggregate, "read_projection", lambda *a, **k: None)
            expected = project(path, mode)
        if mode.get("compact"):
            for result in (actual, expected):
                result["edges"].sort(key=lambda edge: (edge["source"], edge["target"]))
        assert actual == expected


def test_append_and_late_recipient_update_summary_transactionally(world, monkeypatch):
    writer, path = world
    aggregate.rebuild(writer)
    compare(path, monkeypatch)
    writer.execute("INSERT INTO messages VALUES (3,1,1,'malformed','normal')")
    writer.commit()
    compare(path, monkeypatch)
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES (3,2,'to')")
    writer.commit()
    compare(path, monkeypatch)
    writer.execute("UPDATE message_recipients SET read_ts='2026-12-01' WHERE message_id=3")
    writer.commit()
    assert aggregate.read_projection(writer, 1) is not None
    writer.execute("INSERT INTO messages VALUES (4,1,3,1780000000000000,'normal')")
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES (4,4,'cc')")
    writer.rollback()
    compare(path, monkeypatch)
    reader = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        queries = []
        reader.set_trace_callback(queries.append)
        graph_data.build_graph(connection=reader, compact=True)
        assert not any("WITH endpoint_pairs AS" in sql or "SUM(CASE" in sql for sql in queries)
    finally:
        reader.close()


@pytest.mark.parametrize("mutation", [
    "UPDATE messages SET created_ts=1 WHERE id=1",
    "UPDATE messages SET sender_id=3 WHERE id=1",
    "UPDATE message_recipients SET kind='cc' WHERE message_id=1",
    "DELETE FROM message_recipients WHERE message_id=1",
    "INSERT OR REPLACE INTO message_recipients(message_id,agent_id,kind) VALUES(1,2,'cc')",
    "INSERT OR REPLACE INTO messages VALUES(1,1,3,123000000,'normal')",
])
def test_destructive_change_falls_back_then_rebuilds(world, monkeypatch, mutation):
    writer, path = world
    aggregate.rebuild(writer)
    writer.execute(mutation)
    writer.commit()
    assert aggregate.read_projection(writer, 1) is None
    compare(path, monkeypatch)
    aggregate.rebuild(writer)
    assert aggregate.read_projection(writer, 1) is not None
    compare(path, monkeypatch)


def test_reader_snapshot_and_missing_trigger_fallback(world, monkeypatch):
    writer, path = world
    aggregate.rebuild(writer)
    reader = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        reader.execute("BEGIN")
        before = aggregate.read_projection(reader, 1)
        writer.execute("UPDATE message_recipients SET kind='cc' WHERE message_id=1")
        writer.commit()
        assert aggregate.read_projection(reader, 1) == before
        reader.rollback()
        assert aggregate.read_projection(reader, 1) is None
    finally:
        reader.close()
    aggregate.rebuild(writer)
    writer.execute("DROP TRIGGER " + aggregate.PREFIX + "recipient_insert")
    assert aggregate.read_projection(writer, 1) is None
    with pytest.raises(ValueError, match="unexpected graph index schema"):
        aggregate.rebuild(writer)
    compare(path, monkeypatch)


def test_unsupported_schema_and_time_dependent_timestamp_refused(world):
    writer, _ = world
    writer.execute("CREATE UNIQUE INDEX other_unique ON messages(sender_id,created_ts)")
    with pytest.raises(ValueError, match="unsupported Mail schema"):
        aggregate.rebuild(writer)
    assert not aggregate.has_index(writer)
    writer.execute("DROP INDEX other_unique")
    aggregate.rebuild(writer)
    writer.execute("INSERT INTO messages VALUES(3,1,1,'now','normal')")
    writer.commit()
    assert aggregate.read_projection(writer, 1) is None
    with pytest.raises(ValueError, match="unsupported message identity"):
        aggregate.rebuild(writer)


def test_removal_preserves_mail_rows(world, monkeypatch):
    writer, path = world
    before = project(path, {})
    aggregate.rebuild(writer)
    aggregate.remove(writer)
    assert not aggregate.has_index(writer)
    assert project(path, {}) == before


def test_schema_change_even_if_reverted_invalidates_summary(world, monkeypatch):
    writer, path = world
    aggregate.rebuild(writer)
    writer.execute("CREATE INDEX temporary_sender ON messages(sender_id)")
    writer.execute("DROP INDEX temporary_sender")
    assert aggregate.read_projection(writer, 1) is None
    compare(path, monkeypatch)
    aggregate.rebuild(writer)
    assert aggregate.read_projection(writer, 1) is not None


def test_rowid_alias_update_invalidates_summary(world, monkeypatch):
    writer, path = world
    aggregate.rebuild(writer)
    writer.execute("UPDATE messages SET rowid=100 WHERE id=1")
    writer.commit()
    assert aggregate.read_projection(writer, 1) is None
    compare(path, monkeypatch)


def test_other_project_and_agent_renaming_are_projected_at_read_time(world, monkeypatch):
    writer, path = world
    aggregate.rebuild(writer)
    writer.execute("INSERT INTO projects VALUES (2,'other')")
    writer.execute("INSERT INTO agents SELECT 9,2,'Other',model,program,task_description,last_active_ts,inception_ts,retired_at FROM agents WHERE id=1")
    writer.execute("INSERT INTO messages VALUES(4,2,9,123000000,'normal')")
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES(4,2,'to')")
    writer.execute("INSERT INTO messages VALUES(5,1,1,123000000,'normal')")
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES(5,9,'to')")
    writer.execute("UPDATE agents SET name='Renamed' WHERE id=1")
    writer.commit()
    assert aggregate.read_projection(writer, 1) is not None
    compare(path, monkeypatch)


def test_summary_projection_excludes_peer_mail_shadow_agents(world, monkeypatch):
    """The summary path must apply the same local-agent predicate as the SQL path."""
    writer, path = world
    writer.execute("INSERT INTO agents SELECT 10,project_id,'Remote@peer',model,'peer-mail',task_description,last_active_ts,inception_ts,retired_at FROM agents WHERE id=1")
    writer.execute("INSERT INTO messages VALUES(7,1,1,123000000,'normal')")
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES(7,10,'to')")
    writer.execute("INSERT INTO messages VALUES(8,1,10,123000000,'normal')")
    writer.execute("INSERT INTO message_recipients(message_id,agent_id,kind) VALUES(8,1,'to')")
    writer.commit()
    aggregate.rebuild(writer)
    assert aggregate.read_projection(writer, 1) is not None
    for mode in ({}, {"compact": True}):
        edges = project(path, mode)["edges"]
        assert not any("Remote@peer" in (edge["source"], edge["target"]) for edge in edges)
    compare(path, monkeypatch)
