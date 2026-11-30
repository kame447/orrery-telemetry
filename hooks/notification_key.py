"""Read a Mail signal and derive the key used in ``notify-state.json``.

The watcher writes one state row per (agent, notification) and the pruning pass
decides whether such a row may be dropped. Both must agree on what "the same
notification" is, so both call this module instead of re-implementing the rule.

The signal shape comes from ``emit_notification_signal`` in
``packages/agentstack_mail/src/agentstack_mail/storage.py``:

* with metadata, ``message.id`` is the notification key;
* with ``AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_METADATA=false`` there is no
  ``message`` object at all (the file is still named after the message id), so
  the key is derived from the file identity the watcher already records.
"""
from __future__ import annotations

import json
import os
import stat


def read_signal(path, *, expected_info=None):
    """Return ``(message, stat)`` for a stable, readable signal file.

    ``message`` is ``{}`` when the producer omitted metadata, matching what
    the watcher has always accepted. Any read or shape problem raises, and the
    caller must treat the notification as undecidable rather than guessing.
    """
    def snapshot(info):
        return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)

    def open_snapshot(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0)
                       | getattr(os, "O_NONBLOCK", 0))

    options = {"opener": open_snapshot} if expected_info is not None else {}
    with open(path, encoding="utf-8", **options) as handle:
        before = os.fstat(handle.fileno())
        if expected_info is not None and (not stat.S_ISREG(before.st_mode)
                or snapshot(before) != snapshot(expected_info)):
            raise ValueError("signal snapshot changed")
        data = json.load(handle)
        after = os.fstat(handle.fileno())
        if snapshot(before) != snapshot(after):
            raise ValueError("signal changed while reading")
    if not isinstance(data, dict):
        raise ValueError("invalid signal")
    message = data.get("message") or {}
    if not isinstance(message, dict):
        raise ValueError("invalid signal message")
    return message, before


def notification_key(message, info):
    """Return the cache key for a notification, as the watcher records it."""
    value = message.get("id")
    if value:
        return str(value)
    return (f"mtime-{int(info.st_mtime)}-{info.st_dev}:{info.st_ino}:"
            f"{info.st_mtime_ns}:{info.st_size}")
