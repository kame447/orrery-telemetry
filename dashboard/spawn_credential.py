"""Check and atomically replace the credential file of a spawned agent."""

from __future__ import annotations

import logging
import os
import secrets
import stat

# Longest registration token read back from a runtime credential file.
_AGENT_TOKEN_MAX_CHARS = 4096
# Credential states that are a copy interrupted midway (or never started) and
# may therefore be replaced by the complete token.
_SPAWN_CREDENTIAL_REPLACEABLE = ("missing", "empty", "partial")
_SPAWN_CREDENTIAL_STATE_TEXT = {
    "missing": "missing",
    "empty": "empty",
    "partial": "a partial copy",
    "foreign": "holding a different value",
    "oversized": "oversized",
    "not-regular": "not a regular file",
    "not-owned": "owned by another user",
    "unreadable": "unreadable",
}


def _spawn_credential_state(path: str, expected: str) -> str:
    """Classify one spawn credential file without following symlinks.

    ``complete`` only for a regular file owned by this user whose whole content
    is the registered token.  An empty file or a prefix of the token is a copy
    that was interrupted; any other content was not written from this launch's
    token and is never treated as usable or replaceable.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "not-regular"
    if info.st_uid != os.getuid():
        return "not-owned"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode):
            return "not-regular"
        if opened.st_uid != os.getuid():
            return "not-owned"
        raw = handle.read(_AGENT_TOKEN_MAX_CHARS + 2)
    if len(raw) > _AGENT_TOKEN_MAX_CHARS + 1:
        return "oversized"
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return "foreign"
    if not token:
        return "empty"
    if len(token) > _AGENT_TOKEN_MAX_CHARS:
        return "oversized"
    if token == expected:
        return "complete"
    if expected.startswith(token):
        return "partial"
    return "foreign"


def _promote_spawn_credential(path: str, token: str, current_state: str) -> bool:
    """Install ``token`` at ``path`` (mode 0600) in one atomic step.

    The token is written and synced to an exclusive temporary file first, so
    ``path`` never shows a partial copy.  A missing path is claimed with
    link(2), which fails instead of replacing a credential that appeared in
    the meantime; an empty or partial regular file is replaced with rename(2),
    which swaps the directory entry and never writes through a symlink.
    """
    if current_state not in _SPAWN_CREDENTIAL_REPLACEABLE:
        return False
    temp = os.path.join(
        os.path.dirname(path),
        f".{os.path.basename(path)}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(temp, flags, 0o600)
    except OSError as e:
        logging.warning("failed to stage recovery credential %s: %s", path, e)
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
        # Re-inspect right before installing, so a credential that became
        # complete, foreign or a link since the first look is left alone.
        if _spawn_credential_state(path, token) != current_state:
            return False
        if current_state == "missing":
            os.link(temp, path)
        else:
            os.replace(temp, path)
        return True
    except OSError as e:
        logging.warning("failed to install recovery credential %s: %s", path, e)
        return False
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass
