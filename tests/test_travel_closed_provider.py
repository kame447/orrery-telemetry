import ctypes
from contextlib import nullcontext
import errno
import os
import stat
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from dashboard import travel_closed_provider
from dashboard.travel_closed_provider import (POWER_SOURCE_NOTICE, ClosedDisplayHelper, MacSleepSetting,
                                              RecoveryBlocked, power_source_notice)


@pytest.fixture
def provider(tmp_path):
    journal = tmp_path / 'restore'
    state = SimpleNamespace(disabled=0, reading=('battery', 74, 0), now=0,
                            writes=[], release_fails=False, partial_readback=False)

    def pmset(argv, *, check, capture_output, text, timeout, env):
        assert check and capture_output and text and timeout == 2 and env == {'LC_ALL': 'C'}
        assert argv[0] == '/usr/bin/pmset'
        if argv[1:] == ['-g']:
            profile = 'Currently in use:\n sleep 10\n'
            if state.partial_readback:
                return SimpleNamespace(stdout=profile)
            override = '' if state.disabled is None else f' SleepDisabled\t{state.disabled}\n'
            return SimpleNamespace(stdout=f'System-wide power settings:\n{override}{profile}')
        assert argv[1:] in (['-a', 'disablesleep', '0'], ['-a', 'disablesleep', '1'])
        assert journal.read_bytes() == b'0\n'
        if state.release_fails and argv[-1] == '0':
            raise subprocess.TimeoutExpired(argv, timeout)
        state.disabled = int(argv[-1])
        state.writes.append(state.disabled)
        return SimpleNamespace(stdout='')

    def sample():
        if state.reading is None:
            raise OSError('missing observation')
        return state.reading

    def open_helper():
        return ClosedDisplayHelper(journal, MacSleepSetting(pmset), sample, now=lambda: state.now)

    return open_helper, state, journal


def test_lease_owner_and_hard_deadline_survive_renewals(provider):
    open_helper, state, journal = provider
    state.disabled = None  # a complete global section can omit the key on a fresh system
    helper = open_helper()
    handle = helper.acquire(501, 60)
    assert helper.active(501, handle)
    with pytest.raises(PermissionError):
        helper.release(502, handle)
    for state.now in (15, 30, 45, 59):
        helper.renew(501, handle)
    state.now = 60
    helper.tick()
    assert state.writes == [1, 0] and not journal.exists()


@pytest.mark.parametrize('reading', [('battery', 20, 0), ('battery', 74, 2), None])
def test_helper_refuses_unsafe_start_and_restores_if_observation_changes(provider, reading):
    open_helper, state, _ = provider
    helper = open_helper()
    state.reading = reading
    with pytest.raises(OSError):
        helper.acquire(501, 60)
    assert state.writes == []
    state.reading = ('battery', 74, 0)
    helper.acquire(501, 60)
    state.reading = reading
    helper.tick()
    assert state.writes == [1, 0]


def test_release_timeout_keeps_journal_for_retry_and_recovery(provider):
    open_helper, state, journal = provider
    helper = open_helper()
    handle = helper.acquire(501, 60)
    state.release_fails = True
    with pytest.raises(OSError):
        helper.release(501, handle)
    assert journal.exists() and state.disabled == 1
    state.release_fails = False
    open_helper()  # a new helper recovers the old baseline before accepting a lease
    assert state.writes == [1, 0] and not journal.exists()


def test_unowned_override_and_missing_readback_do_not_admit_a_lease(provider):
    open_helper, state, journal = provider
    helper = open_helper()
    for state.disabled in (1, 'unknown'):
        with pytest.raises(OSError):
            helper.acquire(501, 60)
    assert state.writes == [] and not journal.exists()


def test_partial_readback_does_not_acquire_over_an_unowned_override(provider):
    open_helper, state, journal = provider
    helper = open_helper()
    state.disabled = 1
    state.partial_readback = True
    with pytest.raises(OSError):
        helper.acquire(501, 60)
    assert state.disabled == 1 and state.writes == [] and not journal.exists()


def test_partial_readback_keeps_the_journal_until_restore_can_be_verified(provider):
    open_helper, state, journal = provider
    helper = open_helper()
    handle = helper.acquire(501, 60)
    state.partial_readback = True
    with pytest.raises(OSError):
        helper.release(501, handle)
    assert journal.read_bytes() == b'0\n' and state.disabled == 0 and state.writes == [1, 0]
    assert not helper.settled()

    state.partial_readback = False
    helper.tick()
    assert state.disabled == 0 and state.writes == [1, 0] and not journal.exists()


def test_heartbeat_loss_restores_after_a_power_transition(provider):
    open_helper, state, journal = provider
    helper = open_helper()
    state.reading = ('ac', 74, 0)
    helper.acquire(501, 60)
    state.reading = ('battery', 74, 0)
    state.disabled = 0  # macOS skipped the override after disconnecting AC
    helper.tick()
    assert state.writes == [1, 1]
    state.now = 16
    helper.tick()
    assert state.writes == [1, 1, 0] and not journal.exists()


class _Ticks:
    def __init__(self, error=None):
        self.count, self.error, self.seen = 0, error, threading.Event()
        self.retired = False

    def tick(self):
        self.count += 1
        self.seen.set()
        if self.error:
            raise self.error


    def retire(self):
        self.retired = True
        if self.error:
            raise self.error


def test_power_source_notice_checks_before_the_next_poll(monkeypatch):
    monkeypatch.setattr(travel_closed_provider, 'CHECK_SECONDS', 30)
    stop_read, stop_write = os.pipe()
    notice_read, notice_write = os.pipe()
    os.set_blocking(notice_read, False)
    helper = _Ticks()
    stopping = threading.Event()
    watcher = threading.Thread(target=travel_closed_provider._watch,
                               args=(helper, stop_read, notice_read, pytest.fail, stopping))
    watcher.start()
    os.write(notice_write, b'\0\0\0\1' * 2)
    assert helper.seen.wait(2) and helper.count == 1
    stopping.set()
    os.write(stop_write, b'x')
    watcher.join(2)
    assert not watcher.is_alive() and helper.count == 1
    for fd in (stop_read, stop_write, notice_read, notice_write):
        os.close(fd)


def test_blocked_recovery_from_a_notice_stops_the_watchdog():
    stop_read, stop_write = os.pipe()
    notice_read, notice_write = os.pipe()
    os.set_blocking(notice_read, False)
    blocked = []
    os.write(notice_write, b'\0\0\0\1')
    helper = _Ticks(RecoveryBlocked('kept'))
    travel_closed_provider._watch(helper, stop_read, notice_read, blocked.append, threading.Event())
    assert helper.retired and [str(exc) for exc in blocked] == ['kept']
    for fd in (stop_read, stop_write, notice_read, notice_write):
        os.close(fd)


def test_power_source_notice_registers_and_cancels_the_iokit_key():
    calls = []
    read, write = os.pipe()

    def register(name, fd, flags, token):
        calls.append(('register', name, flags))
        ctypes.cast(fd, ctypes.POINTER(ctypes.c_int))[0] = read
        ctypes.cast(token, ctypes.POINTER(ctypes.c_int))[0] = 7
        return 0

    def cancel(token):
        calls.append(('cancel', token))
        return 0

    with power_source_notice(SimpleNamespace(notify_register_file_descriptor=register,
                                             notify_cancel=cancel)) as fd:
        assert fd == read and not os.get_blocking(fd)
    assert calls == [('register', POWER_SOURCE_NOTICE, 0), ('cancel', 7)]
    os.close(read)
    os.close(write)


def test_power_source_notice_falls_back_to_polling_when_registration_fails():
    failed = SimpleNamespace(notify_register_file_descriptor=lambda *args: 1000000,
                             notify_cancel=lambda token: pytest.fail('nothing registered'))
    with power_source_notice(failed) as fd:
        assert fd is None


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS notifyd only')
def test_power_source_notice_registers_without_privileges():
    # Registration only listens; it posts nothing and changes no power setting.
    with power_source_notice() as fd:
        assert fd is not None and fd >= 0


@pytest.mark.parametrize('fault', ['select', 'eof', 'read', 'empty'])
def test_notice_fault_returns_to_bounded_polling(monkeypatch, fault):
    stop, notice = 10, 11
    waits = []
    stopping = threading.Event()

    def select_fds(fds, writes, errors, timeout):
        waits.append((list(fds), timeout))
        if len(waits) == 1:
            if fault == 'select':
                raise OSError(errno.EBADF, 'notice closed')
            return [notice], [], []
        assert fds == [stop]
        if len(waits) == 3:
            stopping.set()
            return [stop], [], []
        return [], [], []

    def read(fd, size):
        assert fd == notice
        if fault == 'read':
            raise OSError(errno.EBADF, 'notice closed')
        if fault == 'empty':
            raise BlockingIOError(errno.EAGAIN, 'spurious readiness')
        return b''

    monkeypatch.setattr(travel_closed_provider.select, 'select', select_fds)
    monkeypatch.setattr(travel_closed_provider.os, 'read', read)
    helper = _Ticks()
    travel_closed_provider._watch(helper, stop, notice, pytest.fail, stopping)
    assert waits == [([stop, notice], travel_closed_provider.CHECK_SECONDS),
                     ([stop], travel_closed_provider.CHECK_SECONDS),
                     ([stop], travel_closed_provider.CHECK_SECONDS)]
    assert helper.count == (1 if fault == 'select' else 2)


@pytest.mark.parametrize('restore_fails', [False, True])
def test_stop_descriptor_failure_retires_helper_and_reports_recovery(monkeypatch, provider, restore_fails):
    open_helper, state, journal = provider
    helper = open_helper()
    helper.acquire(501, 60)
    state.release_fails = restore_fails
    failures = []

    def invalid(*args):
        raise OSError(errno.EBADF, 'stop closed')

    monkeypatch.setattr(travel_closed_provider.select, 'select', invalid)
    travel_closed_provider._watch(helper, 10, None, failures.append, threading.Event())
    assert len(failures) == 1 and isinstance(failures[0], OSError)
    assert not isinstance(failures[0], RecoveryBlocked)
    assert journal.exists() == restore_fails
    assert state.disabled == int(restore_fails)
    state.release_fails = False
    helper.restore()
    with pytest.raises(OSError, match='watchdog'):
        helper.acquire(501, 60)
    assert state.writes == [1, 0]


@pytest.mark.parametrize('unexpected', [False, True], ids=['normal-shutdown', 'lost-writer'])
def test_helper_restores_after_watchdog_stop_pipe_closes(monkeypatch, tmp_path, provider, unexpected):
    open_helper, state, journal = provider
    helper = open_helper()
    directory = MagicMock(wraps=tmp_path)
    directory.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
    directory.__truediv__.side_effect = tmp_path.__truediv__
    stop_read, stop_write = os.pipe()
    system = Mock(wraps=os, O_RDONLY=os.O_RDONLY)
    system.geteuid.return_value = 0
    system.pipe.return_value = stop_read, stop_write
    monkeypatch.setattr(travel_closed_provider, 'os', system)
    monkeypatch.setattr(travel_closed_provider, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(travel_closed_provider, 'Path', lambda _: directory)
    monkeypatch.setattr(travel_closed_provider, '_private_state_directory', lambda _: True)
    monkeypatch.setattr(travel_closed_provider, 'ClosedDisplayHelper', lambda *_: helper)
    monkeypatch.setattr(travel_closed_provider, 'power_source_notice', lambda: nullcontext(None))
    failures = []
    reported = threading.Event()

    def report(exc):
        failures.append(exc)
        reported.set()

    with travel_closed_provider.open_mac_closed_display_helper(report) as worker_helper:
        worker_helper.acquire(501, 60)
        assert state.disabled == 1 and journal.exists()
        if unexpected:
            os.close(stop_write)
            assert reported.wait(2), 'watchdog stopped without reporting loss of its control pipe'
            assert state.disabled == 0 and not journal.exists()
            with pytest.raises(OSError, match='watchdog unavailable'):
                worker_helper.acquire(501, 60)

    assert state.writes == [1, 0] and not journal.exists()
    assert len(failures) == int(unexpected)
    if unexpected:
        assert str(failures[0]) == 'closed-display watchdog control unavailable'


def test_notice_registration_setup_failure_cancels_and_falls_back(monkeypatch):
    calls = []

    def register(name, fd, flags, token):
        ctypes.cast(fd, ctypes.POINTER(ctypes.c_int))[0] = 12
        ctypes.cast(token, ctypes.POINTER(ctypes.c_int))[0] = 7
        return 0

    def set_blocking(*args):
        raise OSError(errno.EBADF, 'notice closed')

    monkeypatch.setattr(travel_closed_provider.os, 'set_blocking', set_blocking)
    lib = SimpleNamespace(notify_register_file_descriptor=register,
                          notify_cancel=lambda token: calls.append(token))
    with power_source_notice(lib) as fd:
        assert fd is None
    assert calls == [7]


def test_restored_journal_never_overwrites_a_later_user_setting(provider):
    open_helper, state, journal = provider
    journal.write_bytes(b'restored\n')
    state.disabled = 1
    helper = open_helper()
    assert not journal.exists() and state.disabled == 1 and state.writes == []
    assert helper.settled() is False
    with pytest.raises(OSError, match='existing sleep override'):
        helper.acquire(501, 60)


def test_restore_deletion_requires_durable_directory_sync(provider, monkeypatch):
    open_helper, state, journal = provider
    helper = open_helper()
    handle = helper.acquire(501, 60)
    sync = helper._sync_directory
    calls = []

    def interrupted_sync():
        calls.append(journal.read_bytes() if journal.exists() else None)
        if len(calls) == 2:
            raise OSError('directory sync unavailable')
        sync()

    monkeypatch.setattr(helper, '_sync_directory', interrupted_sync)
    with pytest.raises(OSError, match='directory sync unavailable'):
        helper.release(501, handle)
    assert calls == [b'restored\n', None]
    assert helper.settled() is False and helper.restore_unconfirmed
    with pytest.raises(OSError, match='pending restore'):
        helper.acquire(501, 60)
    helper.tick()
    assert helper.settled() and not helper.restore_unconfirmed
    assert calls[-1] is None and state.writes == [1, 0]


@pytest.mark.parametrize('stage', ['select', 'tick'])
@pytest.mark.parametrize('restore_fails', [False, True])
def test_unexpected_watchdog_exception_retires_and_reports(provider, monkeypatch, stage, restore_fails):
    open_helper, state, journal = provider
    helper = open_helper()
    helper.acquire(501, 60)
    state.release_fails = restore_fails
    error = UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'malformed power output')

    def fail(*args):
        raise error

    monkeypatch.setattr(travel_closed_provider.select, 'select', fail if stage == 'select' else lambda *args: ([], [], []))
    if stage == 'tick':
        monkeypatch.setattr(helper, 'tick', fail)
    failures = []
    travel_closed_provider._watch(helper, 10, None, failures.append, threading.Event())
    assert len(failures) == 1 and isinstance(failures[0], OSError)
    assert state.disabled == int(restore_fails) and journal.exists() == restore_fails
    with pytest.raises(OSError, match='watchdog unavailable'):
        helper.acquire(501, 60)
    state.release_fails = False
    helper.restore()
    assert state.disabled == 0 and not journal.exists()


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL admission')
def test_recovery_directory_rejects_write_acl_with_private_mode(tmp_path):
    import pwd

    tmp_path.chmod(0o700)
    assert travel_closed_provider._private_state_directory(tmp_path, owner=os.getuid())
    assert not travel_closed_provider._private_state_directory(tmp_path)
    owner = pwd.getpwuid(os.getuid()).pw_name
    subprocess.run(['chmod', '+a', f'user:{owner} allow add_file', str(tmp_path)],
                   check=True, capture_output=True, text=True)
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    assert not travel_closed_provider._private_state_directory(tmp_path, owner=os.getuid())


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL admission')
def test_recovery_directory_rejects_preexisting_links(tmp_path):
    tmp_path.chmod(0o700)
    outside = tmp_path.parent / (tmp_path.name + '-outside')
    outside.write_text('unrelated user data')
    (tmp_path / 'restore.tmp').symlink_to(outside)
    assert not travel_closed_provider._private_state_directory(tmp_path, owner=os.getuid())
    assert outside.read_text() == 'unrelated user data'


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL admission')
def test_recovery_directory_rejects_hardlinks_without_changing_the_target(tmp_path):
    tmp_path.chmod(0o700)
    outside = tmp_path.parent / (tmp_path.name + '-outside')
    outside.write_text('unrelated user data')
    os.link(outside, tmp_path / 'restore.tmp')
    assert not travel_closed_provider._private_state_directory(tmp_path, owner=os.getuid())
    assert outside.read_text() == 'unrelated user data'


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL admission')
def test_shared_acl_guard_allows_read_but_refuses_write(tmp_path):
    import pwd
    from dashboard.travel_closed_paths import safe_acl

    target = tmp_path / 'client'
    target.write_text('fixture')
    owner = pwd.getpwuid(os.getuid()).pw_name
    assert safe_acl(target) and safe_acl(target, empty=True)
    subprocess.run(['chmod', '+a', f'user:{owner} allow read', str(target)],
                   check=True, capture_output=True, text=True)
    assert safe_acl(target) and not safe_acl(target, empty=True)
    subprocess.run(['chmod', '+a', f'user:{owner} allow write', str(target)],
                   check=True, capture_output=True, text=True)
    assert not safe_acl(target)


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL admission')
@pytest.mark.parametrize('change', ['mode', 'inode'])
def test_acl_observation_remains_bound_to_the_callers_permission_check(tmp_path, change):
    from dashboard.travel_closed_paths import safe_acl

    target = tmp_path / 'client'
    target.write_text('original')
    observed = target.lstat()
    if change == 'mode':
        target.chmod(0o777)
    else:
        replacement = tmp_path / 'replacement'
        replacement.write_text('different inode')
        replacement.replace(target)
    assert not safe_acl(target, observed=observed)


@pytest.mark.parametrize('error', [OSError('power read unavailable'),
                                   UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'bad power output')])
def test_owned_recovery_attempts_zero_even_when_reading_fails(provider, monkeypatch, error):
    open_helper, state, journal = provider
    helper = open_helper()
    handle = helper.acquire(501, 60)
    read = helper.setting.read

    def unreadable():
        raise error

    monkeypatch.setattr(helper.setting, 'read', unreadable)
    with pytest.raises(type(error)):
        helper.release(501, handle)
    assert state.disabled == 0 and state.writes == [1, 0]
    assert journal.read_bytes() == b'0\n' and not helper.settled()
    monkeypatch.setattr(helper.setting, 'read', read)
    helper.restore()
    assert helper.settled() and not journal.exists() and state.writes == [1, 0]
