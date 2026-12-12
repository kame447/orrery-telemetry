from contextlib import contextmanager
import http.client
import json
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

    @contextmanager
    def authorize(self, duration_seconds):
        if self.consent.cancelled:
            raise OSError('cancelled')
        yield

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
    power = SignedClosedPower(enabled=True)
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
    power = SignedClosedPower(enabled=True)
    monkeypatch.setattr(power, 'installed', lambda: True)
    power.consent = Consent()
    with power.authorize(60):
        assert power.acquire(16, duration_seconds=60) == lease
    power.consent.cancel()
    with pytest.raises(OSError, match='cancelled'):
        with power.authorize(60):
            power.acquire(16, duration_seconds=60)


class DelayedConsentClient(MockClient):
    def __init__(self, wait):
        self.wait = wait
        self.approved = False

    @contextmanager
    def authorize(self, duration_seconds):
        self.wait()
        self.approved = True
        yield

    def acquire(self, seconds, *, duration_seconds):
        # Also models the old combined consent/acquisition path for regression.
        if not self.approved:
            self.wait()
        return super().acquire(seconds, duration_seconds=duration_seconds)


def test_slow_consent_does_not_consume_the_acquired_lease_watchdog():
    clock = [0]
    native = DelayedConsentClient(lambda: clock.__setitem__(0, clock[0] + 30))
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    modes.closed.now = lambda: clock[0]
    modes.closed.watch = False
    modes.start_closed(1)
    jobs.pop()()
    view = modes.status()
    assert clock[0] == 30 and native.acquired == 1
    assert view['mode'] == 'closed' and view['assertion_active'] is True
    assert view['remaining_seconds'] == 60
    assert modes.stop()['mode'] == 'off'


def test_agents_are_rechecked_after_consent_before_committing_acquisition():
    live = [True]
    native = DelayedConsentClient(lambda: live.__setitem__(0, False))
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: live[0]), native, lambda: live[0], spawn=jobs.append)
    modes.closed.watch = False
    modes.start_closed(1)
    jobs.pop()()
    assert native.acquired == 0
    view = modes.status()
    assert view['mode'] == 'off' and view['reason'] == 'no_live_agents'


def test_stop_after_approval_before_commit_and_stale_generation_cannot_acquire():
    native = MockClient()
    jobs = []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    modes.closed.watch = False
    modes.start_closed(1)
    old_job = jobs.pop()
    stopped = False

    def observe_live():
        nonlocal stopped
        if not stopped:
            stopped = True
            modes.stop()
        return True

    modes.closed.live_agents = observe_live
    old_job()
    assert native.acquired == 0 and modes.status()['mode'] == 'off'
    modes.start_closed(1)
    pending = modes.pending
    old_job()
    assert modes.pending is pending and native.acquired == 0
    jobs.pop()()
    assert modes.status()['mode'] == 'closed' and native.acquired == 1
    modes.stop()


def test_native_helper_is_disabled_without_explicit_opt_in(monkeypatch):
    class UninspectedClient:
        @property
        def parents(self):
            pytest.fail('disabled helper inspected files')

    monkeypatch.setattr('dashboard.travel_closed_client.CLIENT', UninspectedClient())
    monkeypatch.setattr('subprocess.check_output', lambda *args, **kwargs: pytest.fail('disabled helper started a client'))
    power = SignedClosedPower()
    assert power.installed() is False and power.ready() is False
    power.consent = Consent()
    with pytest.raises(OSError, match='not installed'):
        with power.authorize(60):
            pytest.fail('disabled helper approved')


@pytest.mark.parametrize("setting,expected", [(None, False), ("0", False), ("true", False), ("1", True)])
def test_dashboard_requires_the_exact_explicit_helper_setting(monkeypatch, setting, expected):
    from dashboard import server, travel_mode

    monkeypatch.setattr(server, '_TRAVEL_MODE', None)
    monkeypatch.setattr(travel_mode, 'MacPower', lambda: None)
    if setting is None:
        monkeypatch.delenv('ORRERY_CLOSED_DISPLAY_HELPER', raising=False)
    else:
        monkeypatch.setenv('ORRERY_CLOSED_DISPLAY_HELPER', setting)
    assert server._travel_service().native.enabled is expected


@pytest.mark.parametrize("change", ['cancel', 'replace', 'duration'])
def test_prepared_native_consent_cannot_authorize_a_changed_request(tmp_path, monkeypatch, change):
    client = tmp_path / 'mock-client'
    committed = tmp_path / 'committed'
    client.write_text(f'#!{sys.executable}\nimport pathlib, sys\nprint("approved", flush=True)\n'
                      f'if sys.stdin.readline() == "commit\\n": pathlib.Path({str(committed)!r}).write_text("yes")\n')
    client.chmod(0o700)
    monkeypatch.setattr('dashboard.travel_closed_client.CLIENT', client)
    power = SignedClosedPower(enabled=True)
    monkeypatch.setattr(power, 'installed', lambda: True)
    power.consent = Consent()
    with power.authorize(60):
        if change == 'cancel':
            power.consent.cancel()
        elif change == 'replace':
            power.consent = Consent()
        with pytest.raises(OSError):
            power.acquire(16, duration_seconds=120 if change == 'duration' else 60)
    assert not committed.exists()


@pytest.mark.parametrize('fresh', [True, False])
def test_closed_http_requires_local_origin_and_cancels_before_consent(monkeypatch, fresh):
    from dashboard import server
    from test_travel_mode import http_dashboard

    native, jobs = MockClient(), []
    modes = TravelModes(TravelMode(None, lambda: True), native, lambda: True, spawn=jobs.append)
    modes.closed.watch = False
    monkeypatch.setattr(server, 'GLOBAL_MODE', False)
    monkeypatch.setattr(server, 'FRESH_MODE', fresh)
    monkeypatch.setattr(server, '_travel_service', lambda: modes)

    def request(port, method, payload=None, origin='local'):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        headers = {'Content-Type': 'application/json'}
        if origin is not None:
            headers['Origin'] = f'http://127.0.0.1:{port}' if origin == 'local' else origin
        try:
            connection.request(method, '/api/travel-mode', None if payload is None else json.dumps(payload), headers)
            response = connection.getresponse()
            body = response.read()
            return response.status, json.loads(body) if response.status != 403 else {}
        finally:
            connection.close()

    with http_dashboard() as port:
        payload = dict(mode='closed', minutes=1)
        assert request(port, 'POST', payload, origin=None)[0] == 403
        assert request(port, 'POST', payload, origin='http://remote.example')[0] == 403
        for invalid in ({'mode': 'closed'}, {**payload, 'minutes': True}, {**payload, 'extra': 1}):
            assert request(port, 'POST', invalid)[0] == 400
        assert not jobs and native.acquired == 0
        code, view = request(port, 'POST', payload)
        assert code == 200 and view['reason'] == 'awaiting_closed_consent'
        assert request(port, 'POST', payload)[0] == 409
        assert request(port, 'POST', {'mode': 'off'})[1]['assertion_active'] is None
        jobs.pop()()
        assert request(port, 'GET')[1]['mode'] == 'off' and native.acquired == 0


@pytest.mark.parametrize('blocked', ['client', 'directory'])
def test_client_path_write_acl_is_rejected_before_execution(monkeypatch, blocked):
    import stat
    from types import SimpleNamespace
    from dashboard import travel_closed_client as module

    directory = SimpleNamespace(lstat=lambda: SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0))
    client = SimpleNamespace(parents=[directory],
                             lstat=lambda: SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0))
    monkeypatch.setattr(module, 'CLIENT', client)
    monkeypatch.setattr(module, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(module, 'os', SimpleNamespace(geteuid=lambda: 501))
    monkeypatch.setattr(module, 'safe_acl', lambda path, **kwargs: True)
    power = SignedClosedPower(enabled=True)
    assert power.installed()
    denied = client if blocked == 'client' else directory
    monkeypatch.setattr(module, 'safe_acl', lambda path, **kwargs: path is not denied)
    monkeypatch.setattr(module.subprocess, 'check_output', lambda *args, **kwargs: pytest.fail('untrusted client executed'))
    assert not power.installed() and not power.ready()
