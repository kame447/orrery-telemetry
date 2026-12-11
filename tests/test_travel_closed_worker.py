from contextlib import contextmanager
import io
import json
import os
from types import SimpleNamespace
from uuid import UUID

import pytest

from dashboard import travel_closed_worker
from dashboard.travel_closed_provider import ClosedDisplayHelper, RecoveryBlocked
from dashboard.travel_closed_worker import dispatch, run_worker, serve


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


def test_corrupt_recovery_blocks_startup_but_readback_errors_can_retry(tmp_path):
    journal = tmp_path / 'restore'
    reports = []
    output = io.StringIO()
    writes = []

    class Setting:
        unavailable = True

        def read(self):
            if self.unavailable:
                raise OSError('temporarily unavailable')
            return 0

        def write_verified(self, enabled):
            writes.append(enabled)
            assert enabled is False
            assert self.read() == 0

    setting = Setting()

    @contextmanager
    def open_helper(on_blocked):
        yield ClosedDisplayHelper(journal, setting, lambda: ('battery', 74, 0))

    journal.write_bytes(b'invalid')
    run_worker(open_helper, io.BytesIO(), output, reports.append)
    assert len(reports) == 1 and str(reports[0]) == 'unrecognized recovery journal'
    assert journal.read_bytes() == b'invalid' and output.getvalue() == ''
    assert writes == []

    journal.write_bytes(b'0\n')
    with pytest.raises(OSError, match='temporarily unavailable'):
        run_worker(open_helper, io.BytesIO(), output, reports.append)
    assert len(reports) == 1 and journal.read_bytes() == b'0\n'
    assert writes == [False] and output.getvalue() == ''

    setting.unavailable = False
    run_worker(open_helper, io.BytesIO(), output, reports.append)
    assert output.getvalue() == 'ready\n' and not journal.exists()


@pytest.mark.parametrize('blocked', [False, True])
@pytest.mark.parametrize('broken_report', [False, True])
def test_watchdog_failure_exits_even_if_reporting_pipe_breaks(monkeypatch, blocked, broken_report):
    class Exit(Exception):
        pass

    def terminate(code):
        raise Exit(code)

    messages = []

    def write(fd, data):
        assert fd == 5
        messages.append(data)
        if broken_report:
            raise BrokenPipeError()

    class ErrorStream(io.StringIO):
        def write(self, data):
            if broken_report and not blocked:
                raise BrokenPipeError()
            return super().write(data)

    monkeypatch.setattr(travel_closed_worker, 'sys', SimpleNamespace(
        stdout=SimpleNamespace(fileno=lambda: 5), stderr=ErrorStream()))
    monkeypatch.setattr(travel_closed_worker, 'os', SimpleNamespace(
        write=write, _exit=terminate, EX_CONFIG=os.EX_CONFIG, EX_TEMPFAIL=os.EX_TEMPFAIL))
    exc = RecoveryBlocked('invalid journal') if blocked else OSError('control fd unavailable')
    with pytest.raises(Exit) as caught:
        travel_closed_worker.report_failure(exc)
    assert caught.value.args == ((os.EX_CONFIG if blocked else os.EX_TEMPFAIL),)
    assert messages == ([b'blocked\n'] if blocked else [])
