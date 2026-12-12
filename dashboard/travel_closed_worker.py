"""Private, root-side worker. Its only channel is the signed broker's pipe."""

import json
import os
from pathlib import Path
import sys
from uuid import UUID

if __name__ == '__main__':
    # The broker verifies the full payload, fixes PYTHONHOME, and disables
    # user site, site initialization, and unsafe script-directory insertion.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard.travel_closed_provider import RecoveryBlocked, open_mac_closed_display_helper


def dispatch(helper, request):
    if not isinstance(request, dict) or request.keys() != {'uid', 'operation', 'seconds', 'lease'}:
        return None
    uid, operation = request['uid'], request['operation']
    seconds, lease = request['seconds'], request['lease']
    if type(uid) is not int or uid <= 0 or type(seconds) is not int or not isinstance(lease, str):
        return None
    if operation == 'ready' and seconds == 0 and not lease:
        return 'ready'
    if operation == 'settled' and seconds == 0 and not lease:
        return 'true' if helper.settled() else 'false'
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
        except RecoveryBlocked:
            raise
        except (OSError, ValueError, RecursionError):
            result = None
        outgoing.write((result or 'error') + '\n')
        outgoing.flush()


def run_worker(open_helper, incoming, outgoing, report_failure):
    try:
        with open_helper(report_failure) as helper:
            serve(helper, incoming, outgoing)
    except RecoveryBlocked as exc:
        report_failure(exc)


def report_failure(exc):
    # A permanent journal error must retain its record and stop the broker.
    # A failed watchdog control channel instead needs launchd recovery.
    blocked = isinstance(exc, RecoveryBlocked)
    try:
        message = ('Closed-display recovery requires administrator attention' if blocked
                   else 'Closed-display watchdog unavailable')
        print(f'{message}: {exc}', file=sys.stderr, flush=True)
        if blocked:
            os.write(sys.stdout.fileno(), b'blocked\n')
    finally:
        # Even a broken reporting pipe must not leave a worker accepting requests.
        os._exit(os.EX_CONFIG if blocked else os.EX_TEMPFAIL)


if __name__ == '__main__':
    run_worker(open_mac_closed_display_helper, sys.stdin.buffer, sys.stdout, report_failure)
