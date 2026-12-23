"""The small, explicit tool surface exposed to ChatGPT.

Read tools project dashboard rows onto a fixed field list. The only write is
a standalone spawn, split into a dry-run preview and a commit that needs the
preview id plus a caller idempotency key. A commit whose outcome is unknown
is recorded as such and reconciled through spawn status; it is never retried
blindly and never reported as success.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from . import __version__
from .auth import Principal
from .config import AUTH_PAIRING, SCOPE_MESSAGE, SCOPE_READ, SCOPE_SPAWN, GatewayConfig
from .dashboard import DashboardClient, DashboardError
from . import model as scope_model
from . import spawn_catalog
# The launch itself lives in spawn_flow; the names other modules use stay importable from here.
from .spawn_flow import (IDEMPOTENCY_RE, LOOKUP_NAME_RE, MAX_TASK_CHARS, NAME_RE, PREVIEW_RE, PREVIEW_TTL,
                         TEXT_FIELD_LIMIT, UNTRUSTED_NOTE, SpawnFlow, SpawnLedger, ToolError, _bool_or_none,
                         _clip, _digest, _int_or_none, project_spawn_status)


_PATH_MARK = "[path]"
_PERSONAL_ROOTS = r"(?:Users|home|root|private|Volumes|mnt|tmp|var|opt)"
_WEB_URL_OR_PATH = re.compile(rf"""(?ix)
    (?P<url> https?://[a-z0-9_.~:/?\#%&=+@-]+ )
  | [a-z][a-z0-9+-]{{0,30}}:[/\\¥]                 # file:/, C:\, other schemes
  | [~～〜][a-z0-9_.-]*[/\\]                       # ~/, ~user/
  | \$\{{?\w+\}}?[/\\] | %\w+%[/\\]              # $HOME/ and the Windows form
  | %2f | %5c | \\\S
  | (?<![\w./])/\S                                # not a relative path or "work / wait"
  | (?<=[^\s./]\.)/\S                             # "done./data", but not "./data"
  | (?<=[^\x00-\x7f])/[!-~]                       # "場所は/data", but not "日本語/英語"
  | /{_PERSONAL_ROOTS}/
""")
_PATH_IN_URL = re.compile(rf"(?i)^/|//|[=:#@?&+]/|/{_PERSONAL_ROOTS}/|%2f|%5c|%7e|~")
_REGISTRATION_TASK = re.compile(rf"\s*(?:Claude|Codex|Agent) session in(?: {re.escape(_PATH_MARK)}|\s*[./]*\s*\Z)")


def _hide_paths(text: str) -> str:
    """Replace each local path with a mark, from its start to the end of the line.

    A path may contain spaces, so where it ends is unknowable. When a slash
    could be either a path or something else (an API route, a slash command),
    it is hidden: this text leaves the Mac.
    """
    lines = []
    for line in text.split("\n"):
        for match in _WEB_URL_OR_PATH.finditer(line):
            url = match["url"]
            if url is None or _PATH_IN_URL.search(url.partition("://")[2]):
                line = line[:match.start()] + _PATH_MARK
                break
        lines.append(line)
    return "\n".join(lines)


def _clip_public(value: Any, limit: int = TEXT_FIELD_LIMIT) -> str | None:
    """Clip agent-supplied text after hiding paths; a cut or a NUL must not disguise one."""
    return None if value is None else _clip(_hide_paths(str(value).replace("\x00", "")), limit)


def _public_task(value: Any) -> str | None:
    text = _clip_public(value)
    # Registration without a task writes "<CLI> session in <folder>"; that names no work.
    return None if text is None or _REGISTRATION_TASK.match(text) else text


_ACT_STATES = {"work", "wait", "question", "ask", "stalled"}


def project_agent(row: dict) -> dict:
    """Fixed projection: no pane titles, commands, paths or transcripts.

    Instance-scope rows additionally carry the verified Mail identifiers
    (``mail_instance_id``, ``mail_agent_id``) added by the caller. They are
    identifiers, not credentials; no token or private Mail state is exposed.
    """
    stall = row.get("provider_stall")
    act = row.get("act_state")
    annot = row.get("annot") if isinstance(row.get("annot"), dict) else {}
    # The dashboard keeps 40 characters; the path mark and ellipsis must not exceed that.
    role = (_clip_public(annot.get("role"), 40) or "")[:40] or None
    return {
        "name": _clip_public(row.get("name"), 64),
        "category": _clip_public(row.get("category"), 32),
        "running": _bool_or_none(row.get("running")),
        "retired": bool(row.get("retired")) if "retired" in row else None,
        "provider": _clip_public(row.get("provider"), 32),
        "program": _clip_public(row.get("program"), 32),
        "model": _clip_public(row.get("model_raw") or row.get("model"), 64),
        "activity": act if act in _ACT_STATES else None,
        "working_for": _clip_public(row.get("work_disp"), 32),
        "last_active": _int_or_none(row.get("last_active")),
        "created": _int_or_none(row.get("created")),
        "deliverables_count": _int_or_none(row.get("deliv")),
        "background_shells": _int_or_none(row.get("background_shells")),
        "resume_capability": _clip_public(row.get("resume_capability"), 40),
        "provider_stall": _clip_public(stall.get("kind"), 40) if isinstance(stall, dict) else None,
        "task": _public_task(row.get("task")),
        # The current role written after registration. Its group and task stay on the Mac.
        "role": role,
        "role_updated_at": _int_or_none(annot.get("role_updated_at")) if role else None,
    }


def _security(config: GatewayConfig, scope: str) -> list[dict]:
    # Pairing mode is reached only through the operator's own tunnel; ChatGPT presents no credential.
    if config.auth_mode == AUTH_PAIRING:
        return [{"type": "noauth"}]
    return [{"type": "oauth2", "scopes": [scope]}]


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_NAME_PROP = {"type": "string", "pattern": f"^{NAME_RE.pattern}$", "description": "Omit for an available scientist name with a portrait. Specify a custom name only if explicitly requested by the operator; letters only, e.g. WindyFermi"}
_LOOKUP_PROP = {"type": "string", "pattern": f"^{LOOKUP_NAME_RE.pattern}$", "description": "Existing ORRERY agent name, e.g. WindyFermi"}


class ToolRegistry:
    def __init__(self, config: GatewayConfig, dashboard: DashboardClient, *, clock: Callable[[], float] = time.time, message_tools=None,
                 hourly_limit: int | None = None, on_launch: Callable[[dict, bool], None] | None = None):
        self._config = config
        self._dashboard = dashboard
        self._clock = clock
        self._ledger = SpawnLedger(config.state_dir) if config.spawn_enabled and config.state_dir else None
        self._spawn = SpawnFlow(config, dashboard, self._ledger, clock=clock,
                                hourly_limit=hourly_limit, on_launch=on_launch)
        self._handlers: dict[str, tuple[str, Callable[[Principal, dict], dict]]] = {
            "orrery_status": (SCOPE_READ, self._status),
            "orrery_list_agents": (SCOPE_READ, self._list_agents),
            "orrery_get_agent": (SCOPE_READ, self._get_agent),
            "orrery_spawn_status": (SCOPE_READ, self._spawn_status),
        }
        if config.spawn_enabled:
            self._handlers["orrery_spawn_preview"] = (SCOPE_SPAWN, self._spawn_preview)
            self._handlers["orrery_spawn_commit"] = (SCOPE_SPAWN, self._spawn_commit)
        self._messages = None
        if config.message_enabled:
            from .messaging import MessageTools

            self._messages = message_tools or MessageTools(config, dashboard, clock=clock)
            self._handlers.update(self._messages.handlers())

    # -- discovery ---------------------------------------------------------
    def definitions(self) -> list[dict]:
        read_ann = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False, "idempotentHint": True}
        tools = [
            {
                "name": "orrery_status",
                "title": "ORRERY connection status",
                "description": "Report whether this gateway reaches the local ORRERY dashboard, its API generation, and which capabilities this connection has. Set include_spawn_catalog to discover available providers, models, harnesses and efforts. Use first when anything fails.",
                "inputSchema": _schema({"include_spawn_catalog": {"type": "boolean", "default": False}}, []),
                "annotations": read_ann,
                "securitySchemes": _security(self._config, SCOPE_READ),
            },
            {
                "name": "orrery_list_agents",
                "title": "List ORRERY agents",
                "description": "List local ORRERY agents with running state and activity (work/wait/question/stalled). " + UNTRUSTED_NOTE,
                "inputSchema": _schema({"running_only": {"type": "boolean", "default": True, "description": "Only agents whose session is running; false also includes finished, gone, and retired agents in the Dashboard history window"}}, []),
                "annotations": read_ann,
                "securitySchemes": _security(self._config, SCOPE_READ),
            },
            {
                "name": "orrery_get_agent",
                "title": "Get one ORRERY agent",
                "description": "Status of one agent by exact name or, in instance scope, by Mail instance and stable numeric agent ID. " + UNTRUSTED_NOTE,
                "inputSchema": _schema({"name": _LOOKUP_PROP,
                                        "mail_instance_id": {"type": "string"},
                                        "mail_agent_id": {"type": "integer", "minimum": 1}}, []),
                "annotations": read_ann,
                "securitySchemes": _security(self._config, SCOPE_READ),
            },
            {
                "name": "orrery_spawn_status",
                "title": "ORRERY launch status",
                "description": "Launch state (launching/ready/failed) of a recently spawned agent. Use it to confirm a spawn, including one whose result was unknown. " + UNTRUSTED_NOTE,
                "inputSchema": _schema({"name": _LOOKUP_PROP}, ["name"]),
                "annotations": read_ann,
                "securitySchemes": _security(self._config, SCOPE_READ),
            },
        ]
        if self._config.spawn_enabled:
            dirs = sorted(self._config.spawn_dirs)
            tools += [
                {
                    "name": "orrery_spawn_preview",
                    "title": "Preview a new ORRERY agent",
                    "description": "Validate a new standalone agent launch without starting anything (dashboard dry run). Returns a preview_id that orrery_spawn_commit needs. The spawned agent will run on the operator's machine in the chosen directory with its normal permissions.",
                    "inputSchema": _schema(
                        {
                            "task": {"type": "string", "minLength": 1, "maxLength": MAX_TASK_CHARS, "description": "Task for the new agent"},
                            "directory": {"type": "string", "enum": dirs, "description": "Operator-approved directory alias"},
                            "provider": {"type": "string", "pattern": f"^{spawn_catalog.PROVIDER_RE.pattern}$", "default": "claude",
                                         "description": "Provider ID from orrery_status.spawn_providers (e.g. claude, codex, gemini, deepseek, gemma-local)"},
                            "model": {"type": "string", "pattern": f"^{spawn_catalog.MODEL_SELECTOR_RE.pattern}$", "description": "Exact model ID from the catalog; omit for the configured default"},
                            "harness": {"type": "string", "enum": ["claude-code", "codex-cli", "antigravity", "dsh", "hermes"], "description": "Optional harness; omit for the catalog default"},
                            "effort": {"type": "string", "pattern": f"^{spawn_catalog.EFFORT_RE.pattern}$", "description": "Optional model-specific reasoning effort"},
                            "name": _NAME_PROP,
                            "worktree": {"type": "boolean", "default": True, "description": "Run in an isolated git worktree"},
                        },
                        ["task", "directory"],
                    ),
                    # Writes a pending approval record on the Mac, so not read-only.
                    "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False, "idempotentHint": False},
                    "securitySchemes": _security(self._config, SCOPE_SPAWN),
                },
                {
                    "name": "orrery_spawn_commit",
                    "title": "Start a previewed ORRERY agent",
                    "description": "Start the agent from a preview after the user confirmed it (and, when the preview says so, approved its code on the Mac). Repeat calls with the same idempotency_key never start a second agent; they return the recorded outcome. If the outcome is unknown, call orrery_spawn_status instead of committing again.",
                    "inputSchema": _schema(
                        {
                            "preview_id": {"type": "string", "pattern": f"^{PREVIEW_RE.pattern}$"},
                            "idempotency_key": {"type": "string", "pattern": f"^{IDEMPOTENCY_RE.pattern}$", "description": "Caller-chosen unique key for this launch"},
                        },
                        ["preview_id", "idempotency_key"],
                    ),
                    # The started agent runs an arbitrary task with normal local permissions.
                    "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True, "idempotentHint": True},
                    "securitySchemes": _security(self._config, SCOPE_SPAWN),
                },
            ]
        if self._messages is not None:
            tools += self._messages.definitions()
        return tools

    def known(self, name: str) -> bool:
        return name in self._handlers

    def call(self, principal: Principal, name: str, arguments: Any) -> dict:
        entry = self._handlers.get(name)
        if entry is None:
            raise ToolError("unknown_tool", "this tool is not available on this connection")
        scope, handler = entry
        if scope not in principal.scopes:
            raise ToolError("insufficient_scope", f"this tool needs the {scope} scope", scope=scope)
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ToolError("invalid_arguments", "arguments must be an object")
        return handler(principal, arguments)

    _only = staticmethod(SpawnFlow._only)
    _name = staticmethod(SpawnFlow._name)
    _dash = SpawnFlow._dash

    # -- spawn ---------------------------------------------------------------
    def _spawn_status(self, principal: Principal, args: dict) -> dict:
        return self._spawn.status(args)

    def _spawn_preview(self, principal: Principal, args: dict) -> dict:
        return self._spawn.preview(principal.subject, SCOPE_MESSAGE in principal.scopes, args, PREVIEW_TTL)

    def _spawn_commit(self, principal: Principal, args: dict) -> dict:
        return self._spawn.commit(principal.subject, SCOPE_MESSAGE in principal.scopes, args)

    def reconcile_admissions(self, stop: threading.Event | None = None) -> None:
        self._spawn.reconcile_admissions(stop)

    # -- read tools ----------------------------------------------------------
    def _recipient_snapshot(
        self, principal: Principal, *, roster_rows: list[object] | None = None,
    ) -> tuple[str, list[str]]:
        if self._messages is None:
            return "disabled", []
        if SCOPE_MESSAGE not in principal.scopes:
            return "scope_missing", []
        names = self._messages.recipient_snapshot(roster_rows=roster_rows)
        return ("profile_unavailable", []) if names is None else ("configured", names)

    @staticmethod
    def _recipient_state(agent: dict, profile_state: str, names: set[str]) -> str:
        if profile_state != "configured":
            return profile_state
        # Roster names are not canonical Mail IDs. Preview/commit still perform
        # the authoritative identity and retirement checks under the daemon lock.
        return "configured_unverified" if agent.get("name") in names else "not_configured"

    @staticmethod
    def _mail_instance(value: object) -> bool:
        return isinstance(value, str) and bool(scope_model.LEGACY_MAIL_INSTANCE.fullmatch(value)
                                              or scope_model.MAIL_INSTANCE.fullmatch(value))

    def _roster(self, body: dict) -> tuple[str, str | None, list[dict]]:
        mode = body.get("scope_mode", "project")
        instance = body.get("mail_instance_id")
        if mode == "project" and instance is None:
            # Keep old dashboard behavior, without deriving Mail IDs from names.
            return mode, None, [project_agent({"category": "agent", **row}) for row in body["agents"]
                                if isinstance(row, dict) and row.get("display_only") is not True]
        if mode != "instance" or not self._mail_instance(instance):
            raise ToolError("dashboard_unavailable", "unsupported or invalid roster scope")
        agents = []
        ids = set()
        for row in body["agents"]:
            if not isinstance(row, dict):
                raise ToolError("dashboard_unavailable", "invalid instance roster row")
            if row.get("display_only") is True or row.get("category") not in scope_model.LEGACY_CATEGORIES:
                continue
            try:
                identity = scope_model.project_agent(row, "legacy", instance)
            except scope_model.DashboardError:
                raise ToolError("dashboard_unavailable", "unverified instance roster identity") from None
            aid = identity["mail_agent_id"]
            if aid is not None:
                if aid in ids:
                    raise ToolError("dashboard_unavailable", "duplicate Mail agent ID")
                ids.add(aid)
            agent = project_agent(row)
            agent.update({key: identity[key] for key in
                          ("mail_instance_id", "mail_agent_id", "observation", "running", "retired")})
            agents.append(agent)
        return mode, instance, agents

    def _status(self, principal: Principal, args: dict) -> dict:
        self._only(args, {"include_spawn_catalog"})
        include_catalog = args.get("include_spawn_catalog", False)
        if not isinstance(include_catalog, bool):
            raise ToolError("invalid_arguments", "include_spawn_catalog must be boolean")
        try:
            version = self._dashboard.version()
            dashboard = {"reachable": True, "version": _clip(version.get("version"), 32), "api": _int_or_none(version.get("api"))}
            mode = version.get("scope_mode", "project")
            instance = version.get("mail_instance_id")
            if mode == "instance" and self._mail_instance(instance):
                dashboard.update(scope_mode=mode, mail_instance_id=instance)
            elif mode == "project" and instance is None and "runtime_mode" not in version:
                dashboard["scope_mode"] = mode
            else:
                dashboard["scope_mode"] = "unknown"
        except DashboardError as exc:
            dashboard = {"reachable": False, "error": str(exc)}
        profile_state, recipient_names = self._recipient_snapshot(principal)
        providers = []
        if include_catalog and self._config.spawn_enabled and SCOPE_SPAWN in principal.scopes and dashboard["reachable"]:
            providers = spawn_catalog.public_catalog(self._dash(self._dashboard.spawn_catalog))
        return {
            "gateway": {"name": "orrery-chatgpt-mcp", "version": __version__},
            "dashboard": dashboard,
            "connection": {"auth_mode": self._config.auth_mode, "subject": principal.subject, "scopes": sorted(principal.scopes)},
            "capabilities": {
                "read": True,
                "spawn": self._config.spawn_enabled and SCOPE_SPAWN in principal.scopes,
                "spawn_enabled_on_server": self._config.spawn_enabled,
                "spawn_approval": self._config.spawn_approval if self._config.spawn_enabled else None,
                "message_existing_agent": self._messages is not None and SCOPE_MESSAGE in principal.scopes,
                "message_enabled_on_server": self._messages is not None,
                "message_approval": self._config.message_approval if self._messages is not None else None,
                "message_recipients": recipient_names,
                "message_recipient_policy": self._messages.recipient_policy() if self._messages is not None else None,
                "message_recipient_profile": profile_state,
                "message_delivery_contract": ("legacy_project_binding" if self._messages is not None else "disabled"),
                "instance_message_supported": False,
                "message_recipient_count": len(recipient_names) if profile_state == "configured" else None,
                "server_tool_names": sorted(self._handlers),
                "scope_authorized_tool_names": sorted(name for name, (scope, _) in self._handlers.items()
                                                      if scope in principal.scopes),
                "auto_register_spawned": self._config.auto_register_spawned and {SCOPE_SPAWN, SCOPE_MESSAGE} <= principal.scopes,
                "message_sender": "a dedicated orrery-daemon Mail identity configured by the operator; agent owner tokens are never used",
            },
            "spawn_directories": sorted(self._config.spawn_dirs) if self._config.spawn_enabled else [],
            **({"spawn_providers": providers} if include_catalog else {}),
        }

    def _list_agents(self, principal: Principal, args: dict) -> dict:
        self._only(args, {"running_only"})
        running_only = args.get("running_only", True)
        if not isinstance(running_only, bool):
            raise ToolError("invalid_arguments", "running_only must be boolean")
        snapshot = self._dash(self._dashboard.agents_snapshot)
        mode, instance, rows = self._roster(snapshot)
        categories = ("agent",) if running_only else ("agent", "finished", "gone", "retired")
        agents = [agent for agent in rows if agent.get("category") in categories]
        if running_only:
            agents = [a for a in agents if a["running"] is True]
        agents.sort(key=lambda a: (a["running"] is not True, -(a["last_active"] or 0)))
        total = len(agents)
        agents = agents[:200]
        profile_state, recipient_names = self._recipient_snapshot(principal, roster_rows=snapshot["agents"])
        configured = set(recipient_names)
        for agent in agents:
            agent["message_recipient_state"] = self._recipient_state(agent, profile_state, configured)
        return {"count": total, "agents": agents, "scope_mode": mode,
                "mail_instance_id": instance, "note": UNTRUSTED_NOTE}

    def _get_agent(self, principal: Principal, args: dict) -> dict:
        self._only(args, {"name", "mail_instance_id", "mail_agent_id"})
        name = self._name(args) if "name" in args else None
        has_ref = "mail_instance_id" in args or "mail_agent_id" in args
        instance_arg, aid = args.get("mail_instance_id"), args.get("mail_agent_id")
        if (name is None and not has_ref) or (has_ref and
                (not self._mail_instance(instance_arg) or type(aid) is not int or aid <= 0)):
            raise ToolError("invalid_arguments", "supply a name or a complete Mail ID pair")
        snapshot = self._dash(self._dashboard.agents_snapshot)
        mode, instance, rows = self._roster(snapshot)
        if has_ref and mode != "instance":
            raise ToolError("invalid_arguments", "Mail ID lookup requires instance scope")
        matches = [a for a in rows if (name is None or a["name"] == name)
                   and (not has_ref or (a.get("mail_instance_id"), a.get("mail_agent_id")) == (instance_arg, aid))]
        if len(matches) != 1:
            raise ToolError("not_found" if not matches else "ambiguous_agent",
                            "no unique agent matched the requested identity")
        agent = matches[0]
        profile_state, recipient_names = self._recipient_snapshot(principal, roster_rows=snapshot["agents"])
        agent["message_recipient_state"] = self._recipient_state(agent, profile_state, set(recipient_names))
        return {"agent": agent, "scope_mode": mode, "mail_instance_id": instance, "note": UNTRUSTED_NOTE}
