"""Operator API adapter for the same-user local inference manager.

The HTTP layer accepts model identities and fixed operations only. Commands,
unit names, backend addresses and inference credentials stay in the manager.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys


GET_PATH = "/api/local-inference"
ACTION_PATH = GET_PATH + "/action"
PATHS = frozenset({GET_PATH, ACTION_PATH})
MAX_BODY_BYTES = 1024
MAX_REPLY_BYTES = 256 * 1024
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,255}\Z")
ALLOWED_STATUSES = frozenset({200, 202, 400, 409, 503})


def _runtime_directory() -> Path:
    return Path("/run/user") / str(os.geteuid())


def validate_action(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("invalid_local_inference_action")
    action = payload.get("action")
    if not isinstance(action, str):
        raise ValueError("invalid_local_inference_action")
    if action == "configure":
        if set(payload) != {"action", "idle_seconds"}:
            raise ValueError("invalid_local_inference_action")
        seconds = payload["idle_seconds"]
        if type(seconds) is not int or not 60 <= seconds <= 3600:
            raise ValueError("invalid_idle_seconds")
        return {"action": action, "idle_seconds": seconds}
    if action not in {"load", "unload"} or set(payload) != {"action", "model"}:
        raise ValueError("invalid_local_inference_action")
    model = payload["model"]
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
        raise ValueError("invalid_model")
    return {"action": action, "model": model}


def _check_private(path: Path, *, is_socket: bool = False) -> None:
    info = path.lstat()
    expected_type = stat.S_ISSOCK if is_socket else stat.S_ISDIR
    if (not expected_type(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise PermissionError("unsafe_local_inference_runtime")


def _exchange(payload: dict) -> tuple[int, dict]:
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"):
        return 200, {"supported": False, "reason": "unsupported_platform"}
    runtime = _runtime_directory()
    directory = runtime / "orrery-local-inference"
    path = directory / "lifecycle.sock"
    try:
        _check_private(runtime)
        _check_private(directory)
        _check_private(path, is_socket=True)
    except FileNotFoundError:
        return 200, {"supported": False, "reason": "manager_not_configured"}
    except (OSError, ValueError):
        return 503, {"supported": False, "error": "unsafe_local_inference_runtime"}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(str(path))
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", peer)[1] != os.geteuid():
                raise PermissionError("unexpected_local_inference_peer")
            connection.sendall(json.dumps(payload, allow_nan=False).encode() + b"\n")
            with connection.makefile("rb") as reader:
                raw = reader.readline(MAX_REPLY_BYTES + 1)
        if len(raw) > MAX_REPLY_BYTES or not raw.endswith(b"\n"):
            raise ValueError("invalid_local_inference_reply")
        reply = json.loads(raw)
        if (not isinstance(reply, dict) or type(reply.get("status")) is not int
                or reply["status"] not in ALLOWED_STATUSES
                or not isinstance(reply.get("body"), dict)):
            raise ValueError("invalid_local_inference_reply")
        json.dumps(reply["body"], allow_nan=False)
        return reply["status"], reply["body"]
    except (OSError, ValueError, RecursionError, struct.error):
        return 503, {"supported": False, "error": "local_inference_unavailable"}


def status() -> tuple[int, dict]:
    return _exchange({"action": "status"})


def action(payload: object) -> tuple[int, dict]:
    try:
        request = validate_action(payload)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    code, body = _exchange(request)
    if code == 200 and body.get("supported") is False:
        return 503, body
    return code, body
