"""Opt-in launches for a bound dot or Muse, sharing the ChatGPT launch code.

Each connection has its own settings, so allowing ChatGPT to launch never allows
a dot or Muse. Approval is given on the other side's screen, and ORRERY cannot
check that a person gave it; the operator therefore has to name that mode, every
launch is announced on this computer, and launches per hour are capped.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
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
LABELS = {"orrery-dot": "Dots", "orrery-muse": "Muse"}
TOOLS = ("orrery_spawn_status", "orrery_spawn_preview", "orrery_spawn_commit")
DEFAULT_MAX_PER_HOUR = 5

log = logging.getLogger("orrery_chatgpt_mcp")


def _notify(title: str, body: str) -> None:
    """Tell the person at this computer. A missing notice never changes the launch result."""
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", "on run argv", "-e",
                   "display notification (item 2 of argv) with title (item 1 of argv)",
                   "-e", "end run", "--", title, body]
    elif notifier := shutil.which("notify-send"):
        command = [notifier, title, body]
    else:
        log.warning("launch notice not shown: no desktop notifier")
        return
    try:
        shown = subprocess.run(command, capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        shown = False
    if not shown:
        log.warning("launch notice not shown")


@dataclass(frozen=True)
class SpawnSettings:
    program: str
    directories: Mapping[str, str] = field(default_factory=dict)
    max_per_hour: int = DEFAULT_MAX_PER_HOUR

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
        limit = env.get(f"{prefix}_SPAWN_MAX_PER_HOUR", "").strip() or str(DEFAULT_MAX_PER_HOUR)
        if not (limit.isascii() and limit.isdigit() and 1 <= int(limit) <= 20):
            raise ConfigurationError(f"{prefix}_SPAWN_MAX_PER_HOUR must be 1..20")
        return cls(program, directories, int(limit))


class SpawnTools:
    def __init__(self, settings: SpawnSettings, program: str, dashboard_url: str, state_dir: Path):
        if settings.program != program:
            raise ConfigurationError(f"{PREFIXES[settings.program]}_ENABLE_SPAWN is set but this server is bound to {program}")
        config = GatewayConfig(
            dashboard_url=dashboard_url, state_dir=state_dir, spawn_enabled=True,
            spawn_dirs=dict(settings.directories), spawn_approval=APPROVAL_CHAT)
        self._registry = ToolRegistry(
            config, DashboardClient(dashboard_url), hourly_limit=settings.max_per_hour, on_launch=self._announce)
        self._label = LABELS[program]
        self._principal = Principal(program, frozenset({SCOPE_READ, SCOPE_SPAWN}), None, 0)

    def _announce(self, launch: dict, certain: bool) -> None:
        state = "is starting" if certain else "may have started"
        _notify(f"ORRERY launch from {self._label}",
                f"{launch['name']} {state} in {launch['directory']} ({launch['model']})")

    def definitions(self) -> list[dict]:
        tools = [tool for tool in self._registry.definitions() if tool["name"] in TOOLS]
        for tool in tools:
            if tool["name"] == "orrery_spawn_preview":
                # This adapter's orrery_status has no provider list to point to.
                tool["inputSchema"]["properties"]["provider"]["description"] = "Provider ID, e.g. claude or codex"
        return tools

    def invoke(self, name: str, args: dict) -> dict:
        if name not in TOOLS:
            raise ToolError("unknown_tool", "this adapter does not expose that tool")
        try:
            return self._registry.call(self._principal, name, args)
        except LaunchError as exc:
            # This adapter returns only the code and message, so say here which launch to look up.
            launch = f" (name: {exc.data['name']})" if exc.code == "outcome_unknown" else ""
            raise ToolError(exc.code, exc.message + launch) from None
