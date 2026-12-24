"""Opt-in launch preview for a bound dot or Muse, sharing the ChatGPT launch code.

Each connection has its own settings, so allowing ChatGPT to launch never allows
a dot or Muse. Approval is given on the other side's screen, and ORRERY cannot
check that a person gave it; the operator therefore has to name that mode.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .auth import Principal
from .config import APPROVAL_CHAT, SCOPE_READ, SCOPE_SPAWN, GatewayConfig, _ALIAS_RE
from .dashboard import DashboardClient
from .model import ToolError
from .readonly_server import ConfigurationError
from .spawn_flow import ToolError as LaunchError
from .tools import ToolRegistry

PREFIXES = {"orrery-dot": "ORRERY_DOT", "orrery-muse": "ORRERY_MUSE"}
# The commit tool is not published, so nothing can be started from here yet.
TOOLS = ("orrery_spawn_status", "orrery_spawn_preview")
_PREVIEW_DESCRIPTION = (
    "Validate a new standalone agent launch without starting anything (dashboard dry run). "
    "This connection cannot start the agent yet."
)
_PREVIEW_NEXT = "Show this preview to the user. This connection cannot start the agent yet."


@dataclass(frozen=True)
class SpawnSettings:
    program: str
    directories: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "SpawnSettings | None":
        """The one connection that may launch, or None when launching is off."""
        enabled = []
        for program, prefix in PREFIXES.items():
            flag = env.get(f"{prefix}_ENABLE_SPAWN", "").strip()
            if flag not in ("", "0", "1"):
                raise ConfigurationError(f"{prefix}_ENABLE_SPAWN must be 0 or 1")
            if flag == "1":
                enabled.append(program)
        if not enabled:
            return None
        if len(enabled) > 1:
            raise ConfigurationError("enable launches for one connection only: this server serves a dot or a Muse, not both")
        program = enabled[0]
        prefix = PREFIXES[program]
        if env.get(f"{prefix}_SPAWN_APPROVAL", "").strip() != APPROVAL_CHAT:
            raise ConfigurationError(f"{prefix}_ENABLE_SPAWN=1 needs {prefix}_SPAWN_APPROVAL=chat, set explicitly")
        directories: dict[str, str] = {}
        for item in filter(None, (part.strip() for part in env.get(f"{prefix}_SPAWN_DIRS", "").split(","))):
            alias, _, path = (part.strip() for part in item.partition("="))
            if not _ALIAS_RE.fullmatch(alias) or not Path(path).is_absolute():
                raise ConfigurationError(f"{prefix}_SPAWN_DIRS entries are alias=/absolute/path")
            directories[alias] = path
        if not directories:
            raise ConfigurationError(f"{prefix}_ENABLE_SPAWN=1 but {prefix}_SPAWN_DIRS lists no directory")
        return cls(program, directories)


class SpawnTools:
    def __init__(self, settings: SpawnSettings, program: str, dashboard_url: str, state_dir: Path):
        if settings.program != program:
            raise ConfigurationError(f"{PREFIXES[settings.program]}_ENABLE_SPAWN is set but this server is bound to {program}")
        config = GatewayConfig(
            dashboard_url=dashboard_url, state_dir=state_dir, spawn_enabled=True,
            spawn_dirs=dict(settings.directories), spawn_approval=APPROVAL_CHAT)
        self._registry = ToolRegistry(config, DashboardClient(dashboard_url))
        self._principal = Principal(program, frozenset({SCOPE_READ, SCOPE_SPAWN}), None, 0)

    def definitions(self) -> list[dict]:
        tools = [tool for tool in self._registry.definitions() if tool["name"] in TOOLS]
        for tool in tools:
            if tool["name"] == "orrery_spawn_preview":
                tool["description"] = _PREVIEW_DESCRIPTION
                # This adapter's orrery_status has no provider list to point to.
                tool["inputSchema"]["properties"]["provider"]["description"] = "Provider ID, e.g. claude or codex"
        return tools

    def invoke(self, name: str, args: dict) -> dict:
        if name not in TOOLS:
            raise ToolError("unknown_tool", "this adapter does not expose that tool")
        try:
            result = self._registry.call(self._principal, name, args)
        except LaunchError as exc:
            raise ToolError(exc.code, exc.message) from None
        if name == "orrery_spawn_preview":
            result["next"] = _PREVIEW_NEXT
        return result
