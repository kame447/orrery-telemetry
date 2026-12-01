import subprocess
from types import SimpleNamespace

import pytest

from dashboard.travel_closed_provider import ClosedDisplayHelper, MacSleepSetting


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
    assert journal.read_bytes() == b'0\n' and state.writes == [1]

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
