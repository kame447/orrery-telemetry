"""Linux-only, connection-bound local inference. No cloud credential fallback."""
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import time


def local_route(backend_id, spec):
    """Return the single canonical broker URL or None for unrelated refs."""
    ref = spec.get('credential_ref')
    if not isinstance(ref, dict) or ref.get('store') != 'local-inference':
        return None
    if sys.platform != 'linux':
        raise ValueError('unsupported_credential_store')
    urls = spec.get('urls')
    if (not isinstance(backend_id, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', backend_id)
            or backend_id in ('deepseek', 'strata', 'opencode-go')
            or ref != {'store': 'local-inference', 'connection': backend_id}
            or spec.get('kind') != 'strata' or spec.get('model_source') != 'server'
            or any(k in spec for k in ('keychain', 'auth_command', 'key_cmd'))
            or not isinstance(urls, list) or len(urls) != 1 or not isinstance(urls[0], str)):
        raise ValueError('invalid_credential_ref')
    match = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})(?:/v1)?/?', urls[0])
    if not match or int(match[1]) > 65535:
        raise ValueError('invalid_credential_ref')
    return 'http://127.0.0.1:' + match[1] + '/v1'


def _exchange(profile, route):
    # Same-user IPC, not isolation from other programs running as this UID.
    # Only broker-scoped expiring tokens travel on this channel.
    uid = os.geteuid()
    runtime = Path('/run/user') / str(uid)
    directory = runtime / 'orrery-local-inference'
    path = directory / (profile + '.sock')
    for entry, mode in ((runtime, stat.S_IFDIR | 0o700),
                        (directory, stat.S_IFDIR | 0o700), (path, stat.S_IFSOCK | 0o600)):
        meta = entry.lstat()
        if meta.st_uid != uid or meta.st_mode != mode:
            raise ValueError('credential_unavailable')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        deadline = time.monotonic() + 2
        client.settimeout(2)
        client.connect(str(path))
        peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('iII'))
        if struct.unpack('iII', peer)[1] != uid:
            raise ValueError('credential_unavailable')
        client.sendall(f'ISSUE {profile} {route}\n'.encode('ascii'))
        client.shutdown(socket.SHUT_WR)
        reply = bytearray()
        while len(reply) < 66:
            client.settimeout(deadline - time.monotonic())
            chunk = client.recv(66 - len(reply))
            if not chunk:
                break
            reply.extend(chunk)
        return bytes(reply)


def read_local(backend_id, spec):
    route = local_route(backend_id, spec)
    if route is None:
        raise ValueError('invalid_credential_ref')
    try:
        reply = _exchange(backend_id, route)
        if re.fullmatch(rb'[0-9a-f]{64}\n', reply):
            return reply[:-1].decode('ascii')
    except (OSError, ValueError, AttributeError, struct.error):
        pass
    raise ValueError('credential_unavailable')
