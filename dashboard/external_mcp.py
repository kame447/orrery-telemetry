"""Read-only display bindings published by the operator-approved MCP setup."""

from functools import cache
import importlib.util
from pathlib import Path
import sqlite3


NODE_KIND = "external_mcp"


def instance_id(value):
    return history_api().instance_id(value)


def load_bindings(root, mode, instance, project_id=None):
    return history_api().load_bindings(root, mode, instance, project_id)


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
