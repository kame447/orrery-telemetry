"""What the phone may ask of another machine: the fixed routes, their limits and the request checks.

Pure functions: no files, network, locks or caches.
"""

from __future__ import annotations

import re

PEER_RELAY_PREFIX = '/view/peer-relay/'
PEER_RELAY_TIMEOUT = 20.0
# A launch runs the same readiness checks as the desktop form. Keep the
# receipt path alive long enough for the answer; a dropped answer can still be
# recovered by asking /view/spawn/status with the same receipt.
PEER_RELAY_SPAWN_TIMEOUT = 100.0
PEER_RELAY_MAX_POST_BYTES = 12 * 1024 * 1024
PEER_RELAY_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
PEER_LABEL_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
PEER_RELAY_ALLOWED_GET_PATHS = frozenset({
    '/api/edge-messages',
    '/view/history',
    '/view/mail',
    '/view/stickers',
    '/view/message',
    '/view/conversation',
    '/view/conversation/preview',
    '/view/conversation/diff',
    '/view/conversation/detail',
    '/view/conversation/document-media',
    '/view/terminal',
    '/view/portrait',
    '/reader-pane',
    '/view/spawn',
    '/view/spawn/dirs',
    '/view/spawn/dir-search',
    '/view/spawn/status',
})
PEER_RELAY_ALLOWED_POST_PATHS = frozenset({
    '/view/conversation/document',
    '/view/terminal/targets',
    '/view/terminal/preview',
    '/view/terminal/prepare',
    '/view/terminal/commit',
    '/view/terminal/cancel',
    '/view/terminal/status',
    '/view/terminal/image',
    '/view/terminal/file',
    '/view/terminal/keys',
    '/view/terminal/interrupt',
    '/view/terminal/steer',
    '/view/terminal/queue',
    '/view/terminal/approve',
    '/view/terminal/answer',
    '/view/stickers/reply',
    '/view/stickers/dismiss',
    '/view/terminal/escape',
    '/view/terminal/session',
    '/view/spawn',
})
PEER_RELAY_HISTORY_GET_PATHS = frozenset({
    '/view/conversation',
    '/view/conversation/preview',
    '/view/conversation/diff',
    '/view/conversation/detail',
    '/view/conversation/document-media',
})


def _sanitize_peer_relay_header(raw, *, max_len=256):
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > max_len:
        return None
    if not all(0x20 <= ord(c) < 0x7F for c in val):
        return None
    return val


def _validate_peer_relay_target(method, raw_target):
    method_upper = method.upper() if isinstance(method, str) else ''
    if method_upper not in {'GET', 'HEAD', 'POST'}:
        return None
    if not isinstance(raw_target, str) or not raw_target.startswith('/'):
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_target) or '#' in raw_target or '\\' in raw_target:
        return None
    lowered = raw_target.lower()
    if '//' in raw_target or '..' in raw_target or any(
        tok in lowered for tok in ('%2e', '%2f', '%5c', '%00', '%0d', '%0a')
    ):
        return None
    path, sep, query = raw_target.partition('?')
    if path == "/view/stickers" and (method_upper != "GET" or
            (sep and not re.fullmatch(r"before=[1-9][0-9]{0,17}", query))):
        return None
    if '%' in path:
        return None
    if method_upper in {'GET', 'HEAD'}:
        if path not in PEER_RELAY_ALLOWED_GET_PATHS:
            return None
        return path, (f'{path}?{query}' if sep else path)
    if sep or path not in PEER_RELAY_ALLOWED_POST_PATHS:
        return None
    return path, path


def _parse_peer_relay_request(method, raw_request_target):
    if not isinstance(raw_request_target, str) or not raw_request_target.startswith(PEER_RELAY_PREFIX):
        return None
    rest = raw_request_target[len(PEER_RELAY_PREFIX):]
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in rest) or '#' in rest or '\\' in rest:
        return None
    peer_label, sep, tail_rest = rest.partition('/')
    if not sep or not PEER_LABEL_RE.fullmatch(peer_label) or '..' in peer_label:
        return None
    validated = _validate_peer_relay_target(method, '/' + tail_rest)
    if validated is None:
        return None
    relay_path, target = validated
    return peer_label, relay_path, target
