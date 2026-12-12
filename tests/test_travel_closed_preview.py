"""All setting changes in these tests are confined to synthetic journals."""

import http.client
from http.server import ThreadingHTTPServer
import json
from multiprocessing import active_children
from threading import Thread
import time
import uuid

import pytest

from dashboard.travel_closed_preview import PreviewHandler, main, preview_power
from dashboard.travel_mode import TravelMode, WATCHDOG_SECONDS


def test_independent_watchdog_uses_the_hard_deadline_even_after_renewal(tmp_path):
    journal = tmp_path / 'mock.json'
    with preview_power(journal, lambda: ('battery', 74, 0)) as power:
        handle = power.acquire(WATCHDOG_SECONDS, duration_seconds=1)
        assert power.active(handle)
        power.renew(handle, WATCHDOG_SECONDS)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and json.loads(journal.read_text())['sleep_disabled']:
            time.sleep(.05)
        # There were no requests to the worker while it independently restored.
        assert json.loads(journal.read_text()) == {'sleep_disabled': 0, 'lease': None}


def test_disconnect_restores_and_foreign_release_is_refused(tmp_path):
    journal = tmp_path / 'mock.json'
    with preview_power(journal, lambda: ('battery', 74, 0)) as power:
        handle = power.acquire(WATCHDOG_SECONDS, duration_seconds=60)
        with pytest.raises(OSError, match='rejected'):
            power.release(str(uuid.uuid4()))
        assert power.active(handle)
    assert json.loads(journal.read_text()) == {'sleep_disabled': 0, 'lease': None}


def test_watchdog_restart_restores_stale_synthetic_setting(tmp_path):
    journal = tmp_path / 'mock.json'
    journal.write_text(json.dumps({'sleep_disabled': 1, 'lease': {'previous_sleep_disabled': 0}}))
    with preview_power(journal, lambda: ('battery', 74, 0)) as power:
        assert power.call('status') == {'active': False, 'lease_id': None, 'sleep_disabled': 0}
        assert json.loads(journal.read_text())['lease'] is None


def test_cli_restores_the_watchdog_journal_before_serving(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr('sys.argv', ['travel_closed_preview'])
    directory = tmp_path / '.orrery-closed-display-preview'
    directory.mkdir()
    journal = directory / 'settings.json'
    existing = set(active_children())
    with preview_power(journal, lambda: ('battery', 74, 0)) as power:
        power.acquire(WATCHDOG_SECONDS, duration_seconds=60)
        watchdog, = set(active_children()) - existing
        watchdog.kill()
        watchdog.join(timeout=4)
        assert watchdog.exitcode is not None
    assert json.loads(journal.read_text())['sleep_disabled'] == 1

    observed = []

    def capture_status(server):
        observed.append(server.travel.power.call('status'))

    monkeypatch.setattr(ThreadingHTTPServer, 'serve_forever', capture_status)
    main()
    assert observed == [{'active': False, 'lease_id': None, 'sleep_disabled': 0}]
    assert json.loads(journal.read_text()) == {'sleep_disabled': 0, 'lease': None}


@pytest.mark.parametrize(('sample', 'reason'), [
    (('battery', 20, 0), 'low_battery'),
    (('battery', 74, 2), 'thermal_pressure'),
    (('battery', 74, 3), 'thermal_pressure'),
    (None, 'observation_failed'),
])
def test_active_preview_restores_at_safety_thresholds(tmp_path, sample, reason):
    reading = [('battery', 74, 0)]
    with preview_power(tmp_path / 'mock.json', lambda: reading[0]) as power:
        mode = TravelMode(power, lambda: True, watch=False)
        assert mode.start(60)['assertion_active'] is True
        reading[0] = sample
        assert not mode._check(mode.generation)
        assert mode.status()['reason'] == reason
        assert power.call('status')['sleep_disabled'] == 0


def test_preview_http_admission_and_start_stop_contract(tmp_path):
    def request(port, method, payload=None, *, origin=True):
        client = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
        try:
            headers = {'Content-Type': 'application/json'}
            if origin:
                headers['Origin'] = f'http://127.0.0.1:{port}'
            body = json.dumps(payload) if payload is not None else None
            client.request(method, '/api/travel-mode', body=body, headers=headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    with preview_power(tmp_path / 'mock.json', lambda: ('battery', 74, 0)) as power:
        with ThreadingHTTPServer(('127.0.0.1', 0), PreviewHandler) as server:
            server.travel = TravelMode(power, lambda: True, watch=False)
            listener = Thread(target=server.serve_forever, daemon=True)
            listener.start()
            try:
                port = server.server_port
                start = {'mode': 'closed', 'minutes': 60}
                assert request(port, 'POST', start, origin=False)[0] == 403
                assert request(port, 'POST', {'mode': 'idle', 'minutes': 60})[0] == 400
                assert request(port, 'GET')[1]['mode'] == 'off'
                status, state = request(port, 'POST', start)
                assert status == 200 and state['mode'] == 'closed'
                assert state['closed_display_preview'] is True and state['closed_display_supported'] is False
                assert state['assertion_active'] is True and state['remaining_seconds'] == 3600
                assert request(port, 'POST', start)[0] == 409
                assert request(port, 'POST', {'mode': 'off'})[1]['mode'] == 'off'
                assert power.call('status')['sleep_disabled'] == 0
                power.connection.close()
                assert request(port, 'GET')[1]['mode'] == 'unknown'
            finally:
                server.shutdown()
                listener.join(timeout=3)
