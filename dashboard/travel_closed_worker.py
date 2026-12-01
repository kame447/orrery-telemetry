"""Private, root-side worker. Its only channel is the signed broker's pipe."""

import json
from pathlib import Path
import sys
from uuid import UUID


def dispatch(helper, request):
    if not isinstance(request, dict) or request.keys() != {'uid', 'operation', 'seconds', 'lease'}:
        return None
    uid, operation = request['uid'], request['operation']
    seconds, lease = request['seconds'], request['lease']
    if type(uid) is not int or uid <= 0 or type(seconds) is not int or not isinstance(lease, str):
        return None
    if operation == 'ready' and seconds == 0 and not lease:
        return 'ready'
    if operation == 'acquire' and not lease:
        return str(helper.acquire(uid, seconds))
    if seconds != 0 or operation not in ('active', 'renew', 'release'):
        return None
    handle = UUID(lease)
    if operation == 'active':
        return 'true' if helper.active(uid, handle) else 'false'
    if operation == 'renew':
        helper.renew(uid, handle)
    else:
        helper.release(uid, handle)
    return 'true'


def serve(helper, incoming, outgoing):
    outgoing.write('ready\n')
    outgoing.flush()
    while raw := incoming.readline(1025):
        if len(raw) > 1024 or not raw.endswith(b'\n'):
            return
        try:
            result = dispatch(helper, json.loads(raw))
        except (OSError, ValueError, RecursionError):
            result = None
        outgoing.write((result or 'error') + '\n')
        outgoing.flush()


if __name__ == '__main__':
    # The broker invokes a root-owned script with Python's -I -S flags.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from dashboard.travel_closed_provider import open_mac_closed_display_helper

    with open_mac_closed_display_helper() as helper:
        serve(helper, sys.stdin.buffer, sys.stdout)
