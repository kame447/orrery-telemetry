"""Read-only display bindings published by the operator-approved MCP setup."""

from collections import Counter
from functools import cache
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


NODE_KIND = "external_mcp"
RECORD_KIND = "orrery-external-mcp-node-v1"
INSTANCE = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z")


def instance_id(value):
    return value.replace("-", "") if isinstance(value, str) and INSTANCE.fullmatch(value) else None


def load_bindings(root, mode, instance, project_id=None):
    """Return agent IDs for one authoritative Mail source, using only its private records."""
    identity = instance_id(instance)
    if identity is None:
        return set()
    root = Path(root)
    records = Counter()
    try:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return set()
        for entry in root.glob("*.json"):
            try:
                fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                        continue
                    value = json.loads(stream.read(2049))
                if (not isinstance(value, dict)
                        or set(value) != {"kind", "node_kind", "scope_mode", "mail_instance_id", "project_id", "mail_agent_id"}
                        or value["kind"] != RECORD_KIND or value["node_kind"] != NODE_KIND
                        or value["scope_mode"] != mode or instance_id(value["mail_instance_id"]) != identity
                        or type(value["project_id"]) is not type(project_id) or value["project_id"] != project_id
                        or type(value["mail_agent_id"]) is not int or not 0 < value["mail_agent_id"] < 2**63):
                    continue
                records[value["mail_agent_id"]] += 1
            except (OSError, ValueError):
                continue
    except (OSError, AttributeError):
        return set()
    return {aid for aid, count in records.items() if count == 1}


def display_fields(aid, bindings, instance):
    if type(aid) is int and aid in bindings:
        return dict(node_kind=NODE_KIND, mail_instance_id=instance, mail_agent_id=aid)
    return {}


def project_bindings(con, runtime, project_id):
    """Load the same selected project/instance pairing for roster, graph and Reader."""
    root = Path(runtime) / "external-mcp"
    if not root.is_dir():
        return None, set()
    try:
        row = con.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
    except sqlite3.Error:
        return None, set()
    if row is None or instance_id(row[0]) is None:
        return None, set()
    return row[0], load_bindings(root, "project", row[0], project_id)


@cache
def history_api():
    """Load the stdlib-only Reader from the Mail package or Dashboard payload."""
    try:
        from agentstack_mail import node_history
        return node_history
    except ImportError:
        here = Path(__file__).resolve().parent
        source = here / "node_history.py"
        if not source.is_file():
            source = here.parent / "packages/agentstack_mail/src/agentstack_mail/node_history.py"
        spec = importlib.util.spec_from_file_location("orrery_dashboard_node_history", source)
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        return api
