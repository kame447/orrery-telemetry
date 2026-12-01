"""Travel Mode never exercises real power controls in tests."""

from contextlib import contextmanager
import http.client
import json
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from dashboard import server
from dashboard.travel_mode import TravelMode, WATCHDOG_SECONDS
from _dashboard_http_fixture import dashboard_http_fixture


class Power:
    def __init__(self):
        self.seconds = 0
        self.reading = ('battery', 74, 0)
        self.until = 0
        self.calls = []
        self.verify = True
        self.can_release = True

    def sample(self):
        if self.reading is None:
            raise OSError('sensor failed')
        return self.reading

    def acquire(self, duration, *, duration_seconds):
        assert duration <= duration_seconds
        self.calls.append(('acquire', duration))
        self.until = self.seconds + duration
        return 1

    def active(self, handle):
        assert handle == 1
        return self.verify and self.seconds < self.until

    def renew(self, handle, duration):
        assert 0 < duration <= WATCHDOG_SECONDS and self.active(handle)
        self.calls.append(('renew', duration))
        self.until = self.seconds + duration

    def release(self, handle):
        assert handle == 1
        self.calls.append(('release', handle))
        if not self.can_release:
            raise OSError('release failed')
        self.until = 0


@pytest.fixture
def lease():
    power = Power()
    roster = SimpleNamespace(live=True)
    mode = TravelMode(power, lambda: roster.live, now=lambda: power.seconds, watch=False)
    return mode, power, roster


def test_default_off_manual_stop_and_verified_status(lease):
    mode, power, _ = lease
    assert mode.status() == dict(ok=True, available=True, mode='off', assertion_active=False,
                                 reason='off', remaining_seconds=None, power_source='battery',
                                 battery_percent=74, default_minutes=60, max_minutes=120,
                                 closed_display_supported=False)
    assert not power.calls
    started = mode.start(1)
    assert started['assertion_active'] is True and started['remaining_seconds'] == 60
    assert mode.start(120)['error'] == 'lease_exists'
    assert mode.status()['remaining_seconds'] == 60
    power.reading = ('ac', 74, 0)
    assert mode._check(mode.generation)
    assert mode.status()['power_source'] == 'ac'
    assert mode.stop()['reason'] == 'stopped'
    assert not power.active(1)
    assert not mode._check(mode.generation)


@pytest.mark.parametrize(('reading', 'live', 'reason'), [
    (('battery', 20, 0), True, 'low_battery'),
    (('ac', 12, 0), True, 'low_battery'),
    (('battery', 80, 2), True, 'thermal_pressure'),
    (('battery', 80, 3), True, 'thermal_pressure'),
    (None, True, 'observation_failed'),
    (('battery', 80, 0), False, 'no_live_agents'),
])
def test_safety_conditions_refuse_start_and_release_an_active_lease(lease, reading, live, reason):
    mode, power, roster = lease
    mode.start(60)
    power.seconds = 4
    power.reading, roster.live = reading, live
    assert not mode._check(mode.generation)
    assert mode.status()['reason'] == reason
    assert not power.active(1)
    result = mode.start(60)
    assert not result['ok'] and result['reason'] == reason
    assert power.calls == [('acquire', WATCHDOG_SECONDS), ('release', 1)]


@pytest.mark.parametrize('duration', [True, 0, 121, 1.5, '60'])
def test_invalid_duration_cannot_acquire(lease, duration):
    mode, power, _ = lease
    assert mode.start(duration)['error'] == 'invalid_duration'
    assert power.calls == []


def test_rollover_cannot_exceed_deadline_and_timeout_is_never_zero(lease):
    mode, power, _ = lease
    mode.start(1)
    for second in range(4, 60, 4):
        power.seconds = second
        assert mode._check(mode.generation)
        assert power.until <= 60
    power.seconds = 59.3
    assert not mode._check(mode.generation)
    assert mode.status()['reason'] == 'expired'


def test_watchdog_expires_if_monitor_crashes_and_does_not_restart(lease):
    mode, power, _ = lease
    mode.start(120)
    power.seconds = WATCHDOG_SECONDS
    assert not power.active(1)
    assert mode.status()['reason'] == 'watchdog_expired'
    restarted = TravelMode(power, lambda: True, watch=False)
    assert restarted.status()['mode'] == 'off'
    assert power.calls == [('acquire', WATCHDOG_SECONDS), ('release', 1)]


def test_unverified_assertion_and_failed_release_are_not_shown_active(lease):
    mode, power, _ = lease
    power.verify = False
    assert mode.start(60)['reason'] == 'assertion_unconfirmed'
    power.verify = True
    mode.start(60)
    power.can_release = False
    state = mode.stop()
    assert state['reason'] == 'release_unconfirmed' and state['assertion_active'] is None
    assert not mode.start(60)['ok']
    power.seconds = WATCHDOG_SECONDS
    assert not mode._check(mode.generation)
    assert mode.status()['reason'] == 'stopped'


def test_watcher_retries_release_when_initial_verification_and_release_fail(lease, monkeypatch):
    mode, power, _ = lease
    mode.watch = True
    power.verify = power.can_release = False
    started, retry, finished = Event(), Event(), Event()

    def watch(generation):
        started.set()
        if retry.wait(2):
            mode._check(generation)
        finished.set()

    monkeypatch.setattr(mode, '_watch', watch)
    result = mode.start(60)
    try:
        assert result['assertion_active'] is None and result['reason'] == 'release_unconfirmed'
        assert started.wait(2)
        power.verify = power.can_release = True
    finally:
        retry.set()
    assert finished.wait(2)
    assert power.calls == [('acquire', WATCHDOG_SECONDS), ('release', 1), ('release', 1)]
    assert mode.status()['mode'] == 'off'


def test_status_retries_release_after_unconfirmed_start(lease):
    mode, power, _ = lease
    power.verify = power.can_release = False
    assert mode.start(60)['reason'] == 'release_unconfirmed'
    power.verify = power.can_release = True
    recovered = mode.status()
    assert recovered['reason'] == 'assertion_unconfirmed' and recovered['assertion_active'] is False
    assert mode.start(60)['assertion_active'] is True


def test_stop_cancels_start_during_host_observation(lease):
    mode, power, _ = lease
    observed, proceed = Event(), Event()

    def observe():
        observed.set()
        return proceed.wait(2)

    mode.live_agents = observe
    result = []
    thread = Thread(target=lambda: result.append(mode.start(60)))
    thread.start()
    try:
        assert observed.wait(2)
        assert mode.start(60)['error'] == 'lease_exists'
        assert mode.stop()['mode'] == 'off'
    finally:
        proceed.set()
        thread.join(2)
    assert not thread.is_alive()
    assert result[0]['error'] == 'start_cancelled'
    assert power.calls == []


@pytest.mark.parametrize('scope', ['fresh', 'legacy', 'instance'])
def test_liveness_uses_registered_observations_across_agent_rows(monkeypatch, scope):
    monkeypatch.setattr(server, 'FRESH_MODE', scope == 'fresh')
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', object() if scope == 'instance' else None)
    names = ('First', 'Second', 'Unregistered', 'warm-opus')
    sessions = {name: {'pane_pid': pid} for pid, name in enumerate(names, 1)}
    live_pids = {2, 3, 4}
    monkeypatch.setattr(server, 'tmux_state', lambda: sessions)
    monkeypatch.setattr(server, '_process_tree_snapshot', lambda *, fresh: live_pids if fresh else set())
    monkeypatch.setattr(server, '_agent_process_alive', lambda pid, live, program: pid in live)
    monkeypatch.setattr(server, 'agentmail_state', lambda: ({'First': {}, 'Second': {}, 'warm-opus': {}}, {}))
    monkeypatch.setattr(server, '_roster_scope', lambda: {})

    async def roster():
        return dict(mail_instance_id='fixture', agents=[
            dict(name=name, running=pid in live_pids, retired=False, mail_instance_id='fixture',
                 mail_agent_id=pid, observation={'state': 'observed' if pid != 3 else 'unknown'})
            for pid, name in enumerate(names, 1)
        ])

    monkeypatch.setattr(server, '_fresh_backend', lambda: SimpleNamespace(roster=roster))
    monkeypatch.setattr(server, 'build_agents', lambda **_: [
        dict(name=name, surface='tmux', mail_agent_id=pid, observation={'state': 'observed'})
        for name, pid in (('First', 1), ('Second', 2), ('warm-opus', 4))
    ])
    assert server._travel_has_live_agent()
    live_pids.remove(2)
    assert not server._travel_has_live_agent()


@contextmanager
def http_dashboard():
    httpd = dashboard_http_fixture(server)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_port
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(3)


@pytest.mark.parametrize('fresh', [True, False])
def test_http_admission_and_fixed_payloads(monkeypatch, lease, fresh):
    mode, power, _ = lease
    monkeypatch.setattr(server, 'GLOBAL_MODE', False)
    monkeypatch.setattr(server, 'FRESH_MODE', fresh)
    monkeypatch.setattr(server, '_travel_service', lambda: mode)
    monkeypatch.setenv('AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS', 'http://lan.example')

    def request(port, method, *, origin='own', host=None, body=None, path='/api/travel-mode'):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        headers = {'Content-Type': 'application/json'}
        if origin is not None:
            headers['Origin'] = f'http://127.0.0.1:{port}' if origin == 'own' else origin
        if host:
            headers['Host'] = host
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, json.loads(data) if response.status < 403 or response.status == 409 else None
        finally:
            connection.close()

    with http_dashboard() as port:
        assert request(port, 'GET', origin=None)[0] == 403
        assert request(port, 'GET', origin='http://lan.example', host='lan.example')[0] == 403
        assert request(port, 'GET')[1]['mode'] == 'off'
        start = '{"mode":"idle","minutes":60}'
        assert request(port, 'POST', origin=None, body=start)[0] == 403
        for body in ('{"mode":"closed"}', '{"mode":"off","command":"test"}',
                     '{"mode":"idle","minutes":true}', 'null'):
            assert request(port, 'POST', body=body)[0] == 400
        assert request(port, 'POST', path='/api/travel-mode?extra=1', body=start)[0] == 400
        assert not power.calls
        assert request(port, 'POST', body=start)[1]['remaining_seconds'] == 3600
        assert request(port, 'POST', body=start)[0] == 409
        assert request(port, 'POST', body='{"mode":"off"}')[1]['mode'] == 'off'
