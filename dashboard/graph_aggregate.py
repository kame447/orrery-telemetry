"""Optional, transactionally maintained Mail graph summaries.

No reader installs a schema or opens a writable connection. A writer/operator
must explicitly build the index on a supported database. Inserts update the
summary in the same transaction. Non-append changes invalidate it, and readers
fall back to the original SQL until an explicit rebuild. This is not an event
log and does not assume that MAX(message_id) proves append-only history.
"""
from __future__ import annotations

import re
import sqlite3

PREFIX = "orrery_graph_v1_"
STATE = PREFIX + "state"
MESSAGES = PREFIX + "messages"
PAIRS = PREFIX + "pairs"


def epoch(column):
    return f"""CASE typeof({column})
        WHEN 'integer' THEN CAST({column} / 1000000 AS INTEGER)
        WHEN 'real' THEN CAST({column} / 1000000.0 AS INTEGER)
        WHEN 'text' THEN CAST(strftime('%s', {column}) AS INTEGER)
    END"""


def invalid(column):
    return f"""CASE
        WHEN {column} IS NULL THEN 0
        WHEN typeof({column}) = 'text' AND trim({column}) = '' THEN 0
        WHEN ({epoch(column)}) IS NULL THEN 1
        ELSE 0
    END"""


def _latest(table):
    return f"""CASE WHEN {table}.last_ts IS NULL THEN excluded.last_ts
        WHEN excluded.last_ts IS NULL THEN {table}.last_ts
        ELSE MAX({table}.last_ts, excluded.last_ts) END"""


def _message_supported(row):
    return " AND ".join(f"typeof({row}.{col}) = 'integer'"
                        for col in ("id", "project_id", "sender_id")) + (
        f" AND (typeof({row}.created_ts) != 'text' OR "
        f"lower(trim({row}.created_ts)) NOT IN ('now','subsec','subsecond'))"
    )


def _recipient_supported(row):
    return f"""typeof({row}.message_id) = 'integer'
        AND typeof({row}.agent_id) = 'integer' AND typeof({row}.kind) = 'text'"""


def _schema():
    sql = {
        STATE: f"""CREATE TABLE {STATE} (
            id INTEGER PRIMARY KEY CHECK(id=1), valid INTEGER NOT NULL CHECK(valid IN (0,1)),
            schema_version INTEGER NOT NULL)""",
        MESSAGES: f"""CREATE TABLE {MESSAGES} (
            project_id INTEGER PRIMARY KEY, last_ts INTEGER,
            invalid_count INTEGER NOT NULL CHECK(invalid_count >= 0))""",
        PAIRS: f"""CREATE TABLE {PAIRS} (
            project_id INTEGER NOT NULL, s INTEGER NOT NULL, r INTEGER NOT NULL,
            kind TEXT NOT NULL, cnt INTEGER NOT NULL CHECK(cnt > 0), last_ts INTEGER,
            PRIMARY KEY(project_id,s,r,kind)) WITHOUT ROWID""",
    }
    invalidate = f"UPDATE {STATE} SET valid=0 WHERE id=1"
    def trigger(name, event, table, body, when=""):
        name = PREFIX + name
        sql[name] = f"CREATE TRIGGER {name} {event} ON {table} {when} BEGIN {body}; END"

    # REPLACE can omit delete triggers with recursive_triggers=OFF.
    trigger("message_before_insert", "BEFORE INSERT", "messages", invalidate,
            """WHEN EXISTS(SELECT 1 FROM messages WHERE id=NEW.id)
               OR EXISTS(SELECT 1 FROM message_recipients WHERE message_id=NEW.id)""")
    trigger("message_insert", "AFTER INSERT", "messages", f"""
        {invalidate} AND NOT ({_message_supported("NEW")});
        INSERT INTO {MESSAGES}(project_id,last_ts,invalid_count)
        SELECT NEW.project_id,{epoch("NEW.created_ts")},{invalid("NEW.created_ts")}
        WHERE (SELECT valid FROM {STATE} WHERE id=1)=1
        ON CONFLICT(project_id) DO UPDATE SET
          last_ts={_latest(MESSAGES)},invalid_count={MESSAGES}.invalid_count+excluded.invalid_count
    """.strip())
    trigger("message_update", "AFTER UPDATE", "messages",
            invalidate, "WHEN OLD.id IS NOT NEW.id OR OLD.project_id IS NOT NEW.project_id OR OLD.sender_id IS NOT NEW.sender_id OR OLD.created_ts IS NOT NEW.created_ts OR typeof(OLD.created_ts) != typeof(NEW.created_ts)")
    trigger("message_delete", "AFTER DELETE", "messages", invalidate)
    trigger("recipient_before_insert", "BEFORE INSERT", "message_recipients", invalidate,
            "WHEN EXISTS(SELECT 1 FROM message_recipients WHERE message_id=NEW.message_id AND agent_id=NEW.agent_id)")
    trigger("recipient_insert", "AFTER INSERT", "message_recipients", f"""
        {invalidate} AND (NOT ({_recipient_supported("NEW")})
          OR NOT EXISTS(SELECT 1 FROM messages WHERE id=NEW.message_id));
        INSERT INTO {PAIRS}(project_id,s,r,kind,cnt,last_ts)
        SELECT m.project_id,m.sender_id,NEW.agent_id,NEW.kind,1,{epoch("m.created_ts")}
        FROM messages m WHERE m.id=NEW.message_id AND
          (SELECT valid FROM {STATE} WHERE id=1)=1
        ON CONFLICT(project_id,s,r,kind) DO UPDATE SET
          cnt={PAIRS}.cnt+1,last_ts={_latest(PAIRS)}
    """.strip())
    trigger("recipient_update", "AFTER UPDATE", "message_recipients",
            invalidate, "WHEN OLD.message_id IS NOT NEW.message_id OR OLD.agent_id IS NOT NEW.agent_id OR OLD.kind IS NOT NEW.kind")
    trigger("recipient_delete", "AFTER DELETE", "message_recipients", invalidate)
    return sql


SCHEMA = _schema()


def _canonical(sql):
    return " ".join(sql.strip().rstrip(";").split()) if isinstance(sql, str) else None


def _matches(con):
    rows = con.execute("SELECT name,sql FROM sqlite_master WHERE name GLOB ?", (PREFIX + "*",))
    existing = {row[0]: _canonical(row[1]) for row in rows}
    return existing == {name: _canonical(sql) for name, sql in SCHEMA.items()}


def _source_contract(con):
    """Accept only the known key/column structure, not arbitrary SQLite schemas."""
    for table, required, key in (
        ("agents", ("id", "project_id", "name"), ("id",)),
        ("projects", ("id", "human_key"), ("id",)),
        ("messages", ("id", "project_id", "sender_id", "created_ts"), ("id",)),
        ("message_recipients", ("message_id", "agent_id", "kind"), ("message_id", "agent_id")),
    ):
        definition = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if definition is None or not isinstance(definition[0], str):
            return False
        # The derived keys use the normal SQLite comparison semantics.
        # Refuse custom collations and generated/virtual source columns.
        if re.search(r"\b(?:COLLATE|GENERATED|VIRTUAL)\b", definition[0], re.IGNORECASE):
            return False
        columns = list(con.execute(f"PRAGMA table_info({table})"))
        if not set(required) <= {r[1] for r in columns}:
            return False
        pk = tuple(r[1] for r in sorted((r for r in columns if r[5]), key=lambda r: r[5]))
        if pk != key:
            return False
        # An additional UNIQUE constraint could make OR REPLACE delete a
        # different key without firing its delete trigger.
        for index in con.execute(f"PRAGMA index_list({table})"):
            if table in ("messages", "message_recipients") and index[2] and index[3] != "pk":
                return False
    return True


def has_index(con):
    """Cheap presence check before starting a graph read transaction."""
    try:
        return con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (STATE,)
        ).fetchone() is not None
    except sqlite3.Error:
        return False


def rebuild(con):
    """Create/rebuild a summary atomically; caller must explicitly opt in.

    Reject unexpected same-prefix objects instead of overwriting them. Must
    own the transaction, so a failed build never publishes a partial index.
    """
    if con.in_transaction:
        raise ValueError("graph index rebuild needs its own transaction")
    # Readers can retain a snapshot during runtime observation. Only opt into
    # the index on an existing WAL database, without changing journal mode.
    if con.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        raise ValueError("graph index requires an existing WAL database")
    con.execute("BEGIN IMMEDIATE")
    try:
        if not _source_contract(con):
            raise ValueError("unsupported Mail schema")
        objects = list(con.execute("SELECT name FROM sqlite_master WHERE name GLOB ?", (PREFIX + "*",)))
        if objects and not _matches(con):
            raise ValueError("unexpected graph index schema")
        if not objects:
            for sql in SCHEMA.values():
                con.execute(sql)
        if con.execute(f"SELECT 1 FROM messages m WHERE NOT ({_message_supported('m')}) LIMIT 1").fetchone():
            raise ValueError("unsupported message identity")
        if con.execute(f"""SELECT 1 FROM message_recipients mr LEFT JOIN messages m ON m.id=mr.message_id
            WHERE NOT ({_recipient_supported('mr')}) OR m.id IS NULL LIMIT 1""").fetchone():
            raise ValueError("unsupported recipient identity")
        for table in (STATE, MESSAGES, PAIRS):
            con.execute(f"DELETE FROM {table}")
        con.execute(f"""INSERT INTO {MESSAGES}(project_id,last_ts,invalid_count)
            SELECT project_id,MAX({epoch('created_ts')}),SUM({invalid('created_ts')})
            FROM messages GROUP BY project_id""")
        con.execute(f"""INSERT INTO {PAIRS}(project_id,s,r,kind,cnt,last_ts)
            SELECT m.project_id,m.sender_id,mr.agent_id,mr.kind,COUNT(*),MAX({epoch('m.created_ts')})
            FROM messages m JOIN message_recipients mr ON mr.message_id=m.id
            GROUP BY m.project_id,m.sender_id,mr.agent_id,mr.kind""")
        version = con.execute("PRAGMA schema_version").fetchone()[0]
        con.execute(f"INSERT INTO {STATE} VALUES (1,1,?)", (version,))
        con.commit()
    except BaseException:
        con.rollback()
        raise


def remove(con):
    """Remove only a recognized index, without touching Mail data."""
    if con.in_transaction:
        raise ValueError("graph index removal needs its own transaction")
    con.execute("BEGIN IMMEDIATE")
    try:
        if not _matches(con):
            raise ValueError("unrecognized graph index schema")
        for name in reversed(SCHEMA):
            con.execute(f"DROP {'TRIGGER' if name not in (STATE, MESSAGES, PAIRS) else 'TABLE'} {name}")
        con.commit()
    except BaseException:
        con.rollback()
        raise


def read_projection(con, project_id, *, compact=False, lineage_only=False, agent_filter=None):
    """Return (latest, invalid_count, edges) or None for the original SQL.

    Schema, validity marker and summary rows must be seen in one SQLite
    snapshot. No DDL, write, or repair happens on the dashboard path.
    """
    owned = not con.in_transaction
    try:
        if owned:
            con.execute("BEGIN")
        if (con.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal"
                or not _matches(con) or not _source_contract(con)):
            return None
        status = con.execute(f"SELECT valid,schema_version FROM {STATE} WHERE id=1").fetchone()
        version = con.execute("PRAGMA schema_version").fetchone()[0]
        if status is None or status[0] != 1 or status[1] != version:
            return None
        row = con.execute(f"SELECT last_ts,invalid_count FROM {MESSAGES} WHERE project_id=?", (project_id,)).fetchone()
        latest, invalid_count = (row[0], row[1]) if row else (None, 0)
        edges = []
        if not lineage_only:
            projection = "DISTINCT sa.name,ra.name" if compact else "sa.name,ra.name,SUM(p.cnt),MAX(p.last_ts),p.kind"
            group = "" if compact else "GROUP BY sa.name,ra.name,p.kind"
            # Peer-mail shadow rows are not local graph members (same predicate as the SQL path).
            local = f"AND {agent_filter('sa')} AND {agent_filter('ra')}" if agent_filter else ""
            for r in con.execute(f"""SELECT {projection}
                FROM {PAIRS} p JOIN agents sa ON sa.id=p.s AND sa.project_id=?
                JOIN agents ra ON ra.id=p.r AND ra.project_id=?
                WHERE p.project_id=? {local} {group}""", (project_id, project_id, project_id)):
                edge = {"source": r[0], "target": r[1]}
                if not compact:
                    edge.update(count=r[2], last_ts=r[3], kind=r[4])
                edges.append(edge)
        return (None if compact or lineage_only else latest, invalid_count, edges)
    except sqlite3.Error:
        return None
    finally:
        if owned and con.in_transaction:
            con.rollback()
