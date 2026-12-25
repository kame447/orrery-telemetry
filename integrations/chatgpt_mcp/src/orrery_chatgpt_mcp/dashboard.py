"""Loopback client for the existing ORRERY dashboard API.

Only the routes in ``_ROUTES`` can be called. The base URL is a validated
loopback literal from configuration and redirects are never followed, so no
tool argument can steer a request elsewhere (SSRF) or onto another route.
"""
from __future__ import annotations

import http.client
import json
import re
import secrets
from urllib.parse import quote, urlsplit

MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_ROUTES = {
    ("GET", "/api/version"),
    ("GET", "/api/agents"),
    ("GET", "/api/spawn-status"),
    ("GET", "/api/name-status"),
    ("GET", "/api/suggest-name"),
    ("GET", "/api/spawn-names"),
    ("GET", "/api/edge-messages"),
    ("GET", "/api/mail/terminal-delivery"),
    ("POST", "/api/spawn"),
}


class DashboardError(Exception):
    """The dashboard could not give a usable answer.

    ``outcome_unknown`` is set when a write may have been applied even
    though no answer arrived; callers must reconcile instead of retrying.
    """

    def __init__(self, message: str, *, status: int | None = None, body: object = None, outcome_unknown: bool = False):
        super().__init__(message)
        self.status = status
        self.body = body
        self.outcome_unknown = outcome_unknown


class DashboardClient:
    def __init__(self, base_url: str, *, read_timeout: float = 10.0, write_timeout: float = 100.0):
        parts = urlsplit(base_url)
        self._host = parts.hostname
        self._port = parts.port or 80
        self._host_header = parts.netloc
        self._read_timeout = read_timeout
        self._write_timeout = write_timeout

    def _request(self, method: str, path: str, query: dict[str, str] | None = None, body: dict | None = None) -> tuple[int, object]:
        if (method, path) not in _ROUTES:
            raise DashboardError(f"route {method} {path} is not allowed")
        target = path
        if query:
            target += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in query.items())
        data = None
        headers = {"Host": self._host_header, "Accept": "application/json", "User-Agent": "orrery-chatgpt-mcp"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        is_write = method != "GET"
        conn = http.client.HTTPConnection(self._host, self._port, timeout=self._write_timeout if is_write else self._read_timeout)
        try:
            conn.connect()
        except OSError as exc:
            conn.close()
            # Nothing can have reached the dashboard before the connection exists.
            raise DashboardError(f"dashboard unreachable: {type(exc).__name__}") from None
        try:
            # From here a write may have been received even if sending fails part way.
            conn.request(method, target, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            status = resp.status
        except (OSError, http.client.HTTPException) as exc:
            # Once the request bytes are out, a spawn may have happened.
            raise DashboardError(f"dashboard connection failed: {type(exc).__name__}", outcome_unknown=is_write) from None
        finally:
            conn.close()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise DashboardError("dashboard response too large", status=status, outcome_unknown=is_write)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            raise DashboardError("dashboard returned non-JSON", status=status, outcome_unknown=is_write) from None
        if 300 <= status < 400:
            raise DashboardError("dashboard redirected; refusing to follow", status=status, outcome_unknown=is_write)
        return status, parsed

    def version(self) -> dict:
        status, body = self._request("GET", "/api/version")
        if status != 200 or not isinstance(body, dict):
            raise DashboardError("unexpected /api/version answer", status=status)
        return body

    def agents_snapshot(self) -> dict:
        """Keep roster scope and identity together with its rows."""
        status, body = self._request("GET", "/api/agents")
        if status == 503:
            raise DashboardError("dashboard busy; retry shortly", status=status)
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("agents"), list):
            raise DashboardError("unexpected /api/agents answer", status=status)
        return body

    def agents(self) -> list[dict]:
        return [row for row in self.agents_snapshot()["agents"] if isinstance(row, dict)]

    def spawn_status(self, name: str) -> tuple[int, dict | None]:
        status, body = self._request("GET", "/api/spawn-status", {"name": name})
        if status == 404:
            return 404, None
        if status != 200 or not isinstance(body, dict):
            raise DashboardError("unexpected /api/spawn-status answer", status=status)
        return status, body

    def name_status(self, name: str) -> str:
        status, body = self._request("GET", "/api/name-status", {"name": name})
        if status != 200 or not isinstance(body, dict):
            return "unknown"
        value = body.get("status")
        return value if value in ("available", "occupied", "unknown") else "unknown"

    def spawn_catalog(self) -> list:
        status, body = self._request("GET", "/api/spawn-names")
        if status != 200 or not isinstance(body, dict):
            raise DashboardError("unexpected /api/spawn-names answer", status=status)
        rows = body.get("providers", [])
        if not isinstance(rows, list):
            raise DashboardError("invalid dashboard spawn catalog", status=status)
        return rows

    def suggest_name(self) -> str | None:
        """Use the dashboard's actual scientist vocabulary; never invent a name.

        The dashboard accepts a scientist argument and may return a hyphenated
        suggestion. This legacy gateway needs a separator-free exact identity
        for create-only registration, so remove only the one known separator
        before its separate availability check.
        """
        try:
            status, body = self._request("GET", "/api/spawn-names")
        except DashboardError:
            return None
        if (status != 200 or not isinstance(body, dict)
                or body.get("naming") != "adjective-scientist"
                or not isinstance(body.get("names"), list)):
            return None
        scientists = sorted({
            row["name"] for row in body["names"]
            if isinstance(row, dict) and isinstance(row.get("name"), str)
            and re.fullmatch(r"[A-Z][A-Za-z]{1,38}", row["name"])
            and row.get("portrait") is True and row.get("status") == "available"
        })
        # Limit network calls if the dashboard cannot find a valid suggestion.
        for scientist in secrets.SystemRandom().sample(scientists, min(8, len(scientists))):
            try:
                status, body = self._request("GET", "/api/suggest-name", {"scientist": scientist})
            except DashboardError:
                return None
            raw = body.get("name") if isinstance(body, dict) else None
            if status != 200 or not isinstance(raw, str):
                continue
            if not re.fullmatch(r"[A-Z][A-Za-z]+-?" + re.escape(scientist), raw):
                continue
            name = raw.replace("-", "", 1)
            if re.fullmatch(r"[A-Z][A-Za-z]{2,39}", name):
                return name
        return None

    def edge_messages(self, a: str, b: str, limit: int = 200) -> list[dict]:
        """Recent Mail between two agents in the dashboard's project (for reconciliation only)."""
        status, body = self._request("GET", "/api/edge-messages", {"a": a, "b": b, "limit": str(limit)})
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            raise DashboardError("unexpected /api/edge-messages answer", status=status)
        return [row for row in body["messages"] if isinstance(row, dict)]

    def terminal_delivery(self, message_id: int, recipient: str) -> object:
        """What the Mail watcher recorded for this recipient's terminal, or None. An older dashboard refuses `ids`."""
        _status, body = self._request("GET", "/api/mail/terminal-delivery", {"ids": str(message_id)})
        try:
            return body["deliveries"][str(message_id)][recipient]
        except (KeyError, TypeError):
            return None

    def spawn(self, payload: dict) -> tuple[int, dict]:
        status, body = self._request("POST", "/api/spawn", body=payload)
        if not isinstance(body, dict):
            raise DashboardError("unexpected /api/spawn answer", status=status, outcome_unknown=not payload.get("dry_run"))
        return status, body
