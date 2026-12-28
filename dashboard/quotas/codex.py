"""Codex account quota adapter using the documented App Server API."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from typing import Any

from .base import QuotaBucket, QuotaSnapshot


# How the CLI words a usage request that got no answer (or a server error).
# Anything else, including 401 and 403, may be a sign-in problem.
_UNREACHABLE_ERROR = re.compile(
    r"failed to fetch codex rate limits: (?:error sending request\b|\S+ \S+ failed: (?:429|5\d\d)\b)")
# account/read words a lost connection, a server error and a 403 all this way.
_ACCOUNT_CHECK_FAILED = "workspace routing discovery failed"


class _AccountCheckFailed(RuntimeError):
    pass


class CodexQuotaProvider:
    provider_name = "codex"
    source_name = "codex-app-server"
    ttl_seconds = 120

    def __init__(
        self,
        command: str | None = None,
        *,
        timeout: float = 8.0,
        reader: Callable[..., dict[str, Any]] | None = None,
        home: Path | None = None,
        account_name: str = "default",
        primary: bool = True,
        account_id: str | None = None,
        codex_home: Path | None = None,
        expected_email: str | None = None,
    ) -> None:
        configured = command or os.environ.get("AGENTSTACK_CODEX_BIN", "").strip()
        # "" means the caller verified no usable CLI: run nothing, unlike None.
        self.command = "" if command == "" else configured or shutil.which("codex") or "codex"
        self.timeout = timeout
        if (account_id is None) != (codex_home is None):
            raise ValueError("account_id and codex_home must be provided together")
        if account_id is not None:
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", account_id):
                raise ValueError("invalid Codex account id")
            # Never retain a previous named-account snapshot after an auth error.
            self.manages_fallback = True
            # A timeout or a lost connection says nothing about the sign-in,
            # so the previous value stays, marked stale.
            self.retained_failures = (TimeoutError, ConnectionError)
        self.expected_email = expected_email
        self.codex_home = Path(codex_home).resolve(strict=True) if codex_home is not None else None
        if self.codex_home is not None and not self.codex_home.is_dir():
            raise ValueError("Codex account home must be a directory")
        if self.codex_home is not None and home is not None:
            raise ValueError("specify a single Codex home")
        self.home = self.codex_home or home or default_home()
        self.account_name = account_id or account_name
        if account_id is not None or not primary:
            self.provider_name = f"codex:{self.account_name}"
        self._account_id: str | None = None
        if self.codex_home is not None:
            self._reader = reader or _read_app_server_rate_limits
        else:
            self._reader = reader or partial(_read_app_server_rate_limits, home=self.home)

    def credential_stamp(self) -> tuple[int, int, int] | None:
        try:
            st = (self.home / "auth.json").stat()
        except OSError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    def cache_key(self, stamp):
        # Both the TTL entry and the previous value need an identified response
        # and a way to tell that it still belongs to this login.
        if self._account_id is None or stamp is None:
            return None
        return self.account_name, self.home, self._account_id, stamp

    def read(self) -> QuotaSnapshot:
        if not self.command:
            raise OSError("no usable Codex CLI found")
        observed_at = int(time.time())
        if self.provider_name != "codex" and not self.home.is_dir():
            self._account_id = None
            raise FileNotFoundError
        options: dict[str, Any] = {"timeout": self.timeout}
        if self.codex_home is not None:
            options["codex_home"] = self.codex_home
        if self.expected_email is not None:
            options["expected_email"] = self.expected_email
        payload = self._reader(self.command, **options)
        account = payload.get("accountId")
        self._account_id = account if isinstance(account, str) and account.strip() else None
        snapshot = parse_codex_rate_limits(payload, observed_at=observed_at)
        return replace(snapshot, provider=self.provider_name)


def default_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", "").strip() or "~/.codex").expanduser()


def parse_codex_rate_limits(
    payload: Mapping[str, Any],
    *,
    observed_at: int,
) -> QuotaSnapshot:
    """Normalize windows by duration, never by primary/secondary position."""

    rate_limits = payload.get("rateLimits")
    by_limit_id = payload.get("rateLimitsByLimitId")
    candidates: list[tuple[str, Mapping[str, Any]]] = []

    if isinstance(by_limit_id, Mapping):
        for limit_id, value in by_limit_id.items():
            if isinstance(value, Mapping):
                candidates.append((str(limit_id), value))
    if isinstance(rate_limits, Mapping):
        limit_id = str(rate_limits.get("limitId") or "codex")
        if not any(key == limit_id for key, _ in candidates):
            candidates.append((limit_id, rate_limits))

    # Plan is part of the authenticated quota response; do not inspect tokens.
    plan_types = {record.get("planType") for _, record in candidates
                  if isinstance(record.get("planType"), str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", record["planType"])}
    plan_type = next(iter(plan_types)) if len(plan_types) == 1 else None
    ordered_groups = sorted(
        candidates,
        key=lambda item: (_shortest_valid_window_duration(item[1]), item[0]),
    )
    group_order = {limit_id: index for index, (limit_id, _) in enumerate(ordered_groups)}
    buckets: list[tuple[int, QuotaBucket]] = []
    seen: set[tuple[str, int, int | None]] = set()
    for limit_id, record in candidates:
        for field in ("primary", "secondary"):
            window = record.get(field)
            if not isinstance(window, Mapping):
                continue
            duration_mins = _positive_int(window.get("windowDurationMins"))
            used = window.get("usedPercent")
            if duration_mins is None or used is None:
                continue
            resets_at = _optional_int(window.get("resetsAt"))
            key = (limit_id, duration_mins, resets_at)
            if key in seen:
                continue
            seen.add(key)
            label = _duration_label(duration_mins)
            if len(candidates) > 1:
                label = f"{record.get('limitName') or limit_id} · {label}"
            bucket_id = _safe_id(f"{limit_id}-{duration_mins}m")
            buckets.append(
                (
                    group_order[limit_id],
                    QuotaBucket.from_used(
                        id=bucket_id,
                        label=label,
                        scope="account",
                        used_percent=used,
                        window_seconds=duration_mins * 60,
                        resets_at=resets_at,
                        quality="exact",
                    ),
                )
            )

    buckets.sort(key=lambda item: (item[0], item[1].window_seconds or 0, item[1].id))
    if not buckets:
        return QuotaSnapshot(
            provider="codex",
            source="codex-app-server",
            observed_at=observed_at,
            status="unavailable",
            reason="no_rate_limit_windows",
            plan_type=plan_type,
        )
    return QuotaSnapshot(
        provider="codex",
        source="codex-app-server",
        observed_at=observed_at,
        status="ok",
        buckets=tuple(bucket for _, bucket in buckets),
        plan_type=plan_type,
    )


def _shortest_valid_window_duration(record: Mapping[str, Any]) -> int:
    durations = []
    for field in ("primary", "secondary"):
        window = record.get(field)
        if not isinstance(window, Mapping):
            continue
        duration_mins = _positive_int(window.get("windowDurationMins"))
        if duration_mins is not None and window.get("usedPercent") is not None:
            durations.append(duration_mins)
    return min(durations, default=2**63 - 1)


def _read_app_server_rate_limits(command: str, *, timeout: float,
                                 home: Path | None = None, codex_home: Path | None = None,
                                 expected_email: str | None = None,
                                 identity_only: bool = False) -> dict[str, Any]:
    env = dict(os.environ, CODEX_HOME=str(home)) if home is not None else None
    if codex_home is not None:
        # Explicit profiles must not accidentally inherit an API-key login.
        env = dict(os.environ)
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
            env.pop(key, None)
        env["CODEX_HOME"] = str(codex_home)
    argv = [command, "app-server"]
    if codex_home is not None:
        argv += ["-c", 'cli_auth_credentials_store="file"']
    process = subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    if process.stdin is None or process.stdout is None:
        process.terminate()
        raise RuntimeError("codex app-server did not expose stdio")

    responses: Queue[str | None] = Queue()
    reader = threading.Thread(
        target=_pump_stdout,
        args=(process.stdout, responses),
        name="codex-quota-stdout",
        daemon=True,
    )
    reader.start()
    deadline = time.monotonic() + timeout
    try:
        _write_message(
            process,
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {
                        "name": "orrery-telemetry",
                        "title": "ORRERY Telemetry",
                        "version": "1",
                    }
                },
            },
        )
        _read_response(responses, 1, deadline)
        _write_message(process, {"method": "initialized"})
        if expected_email is not None or identity_only:
            _write_message(process, {"id": 3, "method": "account/read",
                                     "params": {"refreshToken": False}})
            try:
                identity = _read_response(responses, 3, deadline)
            except _AccountCheckFailed:
                if identity_only:
                    raise
                # The usage request's own error tells a lost connection from a
                # refusal. Its values are not used: the account is unchecked.
                _write_message(process, {"id": 2, "method": "account/rateLimits/read"})
                _read_response(responses, 2, deadline)
                raise
            account = identity.get("account") if isinstance(identity, dict) else None
            if (not isinstance(account, dict) or account.get("type") != "chatgpt"
                    or (expected_email is not None and account.get("email") != expected_email)):
                raise RuntimeError("named Codex account identity mismatch")
            if identity_only:
                return {"email": account.get("email")}
        _write_message(process, {"id": 2, "method": "account/rateLimits/read"})
        result = _read_response(responses, 2, deadline)
        if not isinstance(result, dict):
            raise RuntimeError("account/rateLimits/read returned a non-object result")
        return result
    finally:
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
        reader.join(timeout=1)
        if not reader.is_alive():
            process.stdout.close()


def _pump_stdout(stream: Any, responses: Queue[str | None]) -> None:
    try:
        for line in stream:
            responses.put(line)
    except (OSError, UnicodeError):
        pass
    finally:
        responses.put(None)


def _write_message(process: subprocess.Popen[str], message: Mapping[str, Any]) -> None:
    assert process.stdin is not None
    process.stdin.write(json.dumps(dict(message), separators=(",", ":")) + "\n")
    process.stdin.flush()


def _read_response(
    responses: Queue[str | None],
    request_id: int,
    deadline: float,
) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"codex app-server timed out waiting for request {request_id}")
        try:
            line = responses.get(timeout=remaining)
        except Empty as exc:
            raise TimeoutError(
                f"codex app-server timed out waiting for request {request_id}"
            ) from exc
        if line is None:
            raise ConnectionError("codex app-server closed stdout")
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(message, dict) or message.get("id") != request_id:
            continue
        if "error" in message:
            error = message["error"]
            text = error.get("message") if isinstance(error, dict) else None
            if isinstance(text, str) and _UNREACHABLE_ERROR.match(text):
                raise ConnectionError("codex app-server could not reach the usage service")
            if text == _ACCOUNT_CHECK_FAILED:
                raise _AccountCheckFailed("codex app-server could not check the account")
            raise RuntimeError("codex app-server request failed")
        result = message.get("result", {})
        return result if isinstance(result, dict) else {}


def _duration_label(minutes: int) -> str:
    if minutes % 10080 == 0:
        weeks = minutes // 10080
        return "7d" if weeks == 1 else f"{weeks}w"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _optional_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _safe_id(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:-]+", "-", value).strip("-") or "quota"
