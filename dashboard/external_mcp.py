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


def load_display_bindings(root, mode, instance, project_id=None):
    api = history_api()
    loader = getattr(api, "load_display_bindings", None)
    if loader is not None:
        return loader(root, mode, instance, project_id)

    # The Dashboard may be upgraded while the Mail package stays on its old
    # build. Keep that package's Reader membership authoritative and use the
    # bundled reader only for optional display metadata.
    ids = api.load_bindings(root, mode, instance, project_id)
    if not ids:
        return {}
    try:
        loader = getattr(_bundled_history_api(), "load_display_bindings", None)
        display = loader(root, mode, instance, project_id) if loader is not None else {}
    except (ImportError, OSError):
        display = {}
    return {aid: "openai" if display.get(aid) == "openai" else "" for aid in ids}


def display_fields(aid, bindings, instance):
    if type(aid) is not int or aid not in bindings:
        return {}
    fields = dict(node_kind=NODE_KIND, mail_instance_id=instance, mail_agent_id=aid)
    if isinstance(bindings, dict) and bindings[aid] == "openai":
        fields["provider"] = "openai"
    return fields


def apply_display_fields(row, fields):
    if fields and row.get("provider") == "openai" and "provider" not in fields:
        row["provider"] = ""
    row.update(fields)


def project_bindings(con, runtime, project_id, *, for_display=False):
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
    loader = load_display_bindings if for_display else load_bindings
    return row[0], loader(root, "project", row[0], project_id)


@cache
def history_api():
    """Load the stdlib-only Reader from the Mail package or Dashboard payload."""
    try:
        from agentstack_mail import node_history
        return node_history
    except ImportError:
        return _bundled_history_api()


@cache
def _bundled_history_api():
    here = Path(__file__).resolve().parent
    source = here / "node_history.py"
    if not source.is_file():
        source = here.parent / "packages/agentstack_mail/src/agentstack_mail/node_history.py"
    spec = importlib.util.spec_from_file_location("orrery_dashboard_node_history", source)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    return api
