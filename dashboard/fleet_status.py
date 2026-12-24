"""Read-only view of the status file that the local fleet scheduler writes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat


FLEET_SHA = re.compile(r"[0-9a-f]{40}")
FLEET_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+")
FLEET_STATES = frozenset({"current", "updating", "pending_restart", "deferred", "failed"})
FLEET_REASONS = frozenset({
    "live agent sessions exist; update deferred",
    "local checkout has uncommitted changes",
    "previous update needs operator review; use --retry only after resolving it",
    "waiting for the desktop backend to restart",
    "local cockpit health is unavailable",
    "local cockpit identity or restart guard could not be verified",
    "local live roster is unavailable",
    "local live roster could not be verified",
    "Telemetry dashboard is not answering",
    "Telemetry dashboard identity could not be verified",
    "running cockpit is behind its installed revision",
    "existing cockpit update is not yet running",
    "Update check failed; see local scheduler log",
    "No fleet release published yet",
    "Fleet release check unavailable",
    "installer refused before anything was changed; see local scheduler log",
    "orrery-cockpit.service is not installed; restart the cockpit manually",
    "main machine is unavailable",
    "main machine has no fresh status",
    "main machine is not ready to be followed",
    "main machine uses different repositories",
    "CI has not passed for the main machine version",
    "CI status is unavailable",
    "release remote is unavailable",
    "local commits are not on the release remote",
    "running Telemetry version could not be verified",
    "running Telemetry is behind its installed revision",
    "running Telemetry version is unknown; update this machine manually once",
    "main machine does not report that it is the main",
    "the new cockpit cannot start; fix it and restart manually",
})


def fleet_sync_status():
    """Optional, bounded display-only status from the local fleet scheduler."""
    path = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "orrery/fleet/status.json"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_size > 8192:
                return None
            data = json.loads(stream.read(8193))
    except (OSError, ValueError, TypeError):
        return None
    if (not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1
            or not isinstance(data.get("status"), str) or data["status"] not in FLEET_STATES
            or type(data.get("checked_at")) is not int or data["checked_at"] <= 0):
        return None

    def pair(value, pattern):
        if not isinstance(value, dict):
            return None
        return {key: item if isinstance(item, str) and pattern.fullmatch(item) else None
                for key in ("cockpit", "telemetry") for item in (value.get(key),)}

    running = data.get("running_cockpit")
    reason = data.get("reason")
    role = data.get("role")
    return {"schema": 1, "status": data["status"], "checked_at": data["checked_at"],
            # A sub follows only a report that says this machine is the main.
            "role": role if isinstance(role, str) and role in {"main", "sub"} else None,
            "installed": pair(data.get("installed"), FLEET_SHA),
            "released": pair(data.get("released"), FLEET_SHA),
            "repositories": pair(data.get("repositories"), FLEET_REPO),
            "running_cockpit": running if isinstance(running, str) and FLEET_SHA.fullmatch(running) else None,
            "reason": reason if isinstance(reason, str) and reason in FLEET_REASONS else None}
