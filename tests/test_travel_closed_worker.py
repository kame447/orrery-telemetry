import io
import json
from uuid import UUID

from dashboard.travel_closed_worker import dispatch, serve


def test_fixed_requests_and_connection_uid_are_forwarded_to_the_helper():
    handle = UUID('09cbc4d0-1451-4c01-80ef-8d00a4c83d66')
    calls = []

    class Helper:
        def acquire(self, uid, seconds):
            calls.append(('acquire', uid, seconds))
            return handle

        def release(self, uid, lease):
            calls.append(('release', uid, lease))
            if uid != 501:
                raise PermissionError('not the owner')

    request = {'uid': 501, 'operation': 'acquire', 'seconds': 60, 'lease': ''}
    wrong_owner = dict(request, uid=502, operation='release', seconds=0, lease=str(handle))
    invalid = dict(request, executable='/bin/echo')
    assert dispatch(Helper(), invalid) is None
    assert dispatch(Helper(), dict(request, operation='shell')) is None
    assert dispatch(Helper(), dict(request, uid=0)) is None
    frames = [request, wrong_owner, dict(wrong_owner, uid=501)]
    source = io.BytesIO(b''.join(json.dumps(frame).encode() + b'\n' for frame in frames))
    output = io.StringIO()
    serve(Helper(), source, output)
    assert output.getvalue().splitlines() == ['ready', str(handle), 'error', 'true']
    assert calls == [('acquire', 501, 60), ('release', 502, handle), ('release', 501, handle)]


def test_worker_rejects_an_oversized_frame_without_dispatching():
    output = io.StringIO()
    serve(None, io.BytesIO(b' ' * 1025 + b'\n'), output)
    assert output.getvalue() == 'ready\n'
