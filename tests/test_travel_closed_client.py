import sys

import pytest

from dashboard.travel_closed_client import Consent, SignedClosedPower, TravelModes
from dashboard.travel_mode import TravelMode


class MockClient:
    connected = True
    present = True
    handle = None
    refuse_release = False
    acquired = 0

    def ready(self):
        return self.connected

    def installed(self):
        return self.present

    def settled(self):
        return self.connected and self.handle is None

    def sample(self):
        return ('battery', 74, 0)

    def acquire(self, seconds, *, duration_seconds):
        def commit():
            self.acquired += 1
            self.handle = 'closed-lease'

        if self.consent.commit(commit):
            return self.handle
        raise OSError('cancelled')

    def active(self, handle):
        return self.handle == handle

    def release(self, handle):
        if self.refuse_release:
            raise OSError('unconfirmed')
        assert self.handle == handle
        self.handle = None


def test_closed_requires_the_signed_broker_and_preserves_idle_controls():
    native = MockClient()
    native.connected = False
    native.present = False
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True)
    assert modes.status()['closed_display_supported'] is False
    assert modes.start_closed(60)['error'] == 'closed_display_unavailable'
    assert modes.stop()['mode'] == 'off'
    assert native.acquired == 0


def test_stop_before_consent_prevents_a_late_acquisition():
    native = MockClient()
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    start = modes.start_closed(60)
    assert start['mode'] == 'unknown' and start['reason'] == 'awaiting_closed_consent'
    assert modes.stop()['assertion_active'] is None
    jobs.pop()()
    assert modes.status()['mode'] == 'off' and native.acquired == 0


def test_connected_start_reports_closed_and_requires_confirmed_restore():
    native = MockClient()
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    assert modes.start_closed(60)['closed_display_supported'] is True
    jobs.pop()()
    assert modes.status()['mode'] == 'closed' and native.acquired == 1
    native.refuse_release = True
    assert modes.stop()['mode'] == 'unknown'
    native.refuse_release = False
    assert modes.status()['mode'] == 'off'


def test_a_new_telemetry_instance_does_not_claim_another_lease_was_restored():
    native = MockClient()
    jobs = []
    owner = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    owner.start_closed(60)
    jobs.pop()()
    other = TravelModes(TravelMode(None, lambda: True), native, lambda: True)
    assert native.ready() and not native.settled()
    view = other.status()
    assert view['mode'] == 'unknown' and view['assertion_active'] is None
    stopped = other.stop()
    assert not stopped['ok'] and stopped['mode'] == 'unknown' and stopped['assertion_active'] is None
    assert owner.status()['mode'] == 'closed' and native.handle == 'closed-lease'
    assert owner.stop()['mode'] == 'off' and other.status()['mode'] == 'off'


def test_pending_consent_reports_lost_readiness_without_disabling_cancel():
    native = MockClient()
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    assert modes.start_closed(60)['closed_display_supported'] is True
    native.connected = False
    pending = modes.status()
    assert pending['closed_display_supported'] is False
    assert pending['available'] and pending['reason'] == 'awaiting_closed_consent'
    stopped = modes.stop()
    assert stopped['closed_display_supported'] is False and stopped['assertion_active'] is None
    jobs.pop()()
    assert native.acquired == 0


def test_missing_install_does_not_spawn_a_client(monkeypatch):
    power = SignedClosedPower()
    monkeypatch.setattr(power, 'installed', lambda: False)
    monkeypatch.setattr('subprocess.check_output', lambda *args, **kwargs: None)  # Any call would fail on .strip().
    assert power.ready() is False and power.settled() is False


def test_client_drives_the_consent_pipe_without_a_native_broker(tmp_path, monkeypatch):
    client = tmp_path / 'mock-client'
    lease = '09cbc4d0-1451-4c01-80ef-8d00a4c83d66'
    client.write_text(f'#!{sys.executable}\nimport sys\nprint("approved", flush=True)\n'
                      f'if sys.stdin.readline() == "commit\\n": print("{lease}")\n')
    client.chmod(0o700)
    monkeypatch.setattr('dashboard.travel_closed_client.CLIENT', client)
    power = SignedClosedPower()
    monkeypatch.setattr(power, 'installed', lambda: True)
    power.consent = Consent()
    assert power.acquire(16, duration_seconds=60) == lease
    power.consent.cancel()
    with pytest.raises(OSError, match='cancelled'):
        power.acquire(16, duration_seconds=60)
