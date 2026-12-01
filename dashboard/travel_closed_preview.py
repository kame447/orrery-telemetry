"""Isolated closed-display simulator with a local mock settings journal."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import multiprocessing
from pathlib import Path
import threading
import uuid

from .travel_mode import MAX_MINUTES, WATCHDOG_SECONDS, TravelMode, _lease_clock


PROTOCOL = 2  # Rucksack helper envelope. The anonymous preview pipe is private to this run.
LIMIT = 2048
ROUTE = '/api/travel-mode'


class SimulatedLid:
    def __init__(self, journal):
        self.journal = journal
        self.state = json.loads(journal.read_text()) if journal.exists() else {'sleep_disabled': 0, 'lease': None}
        self.restore()

    def _save(self, state):
        # The mock setting and its journal have one atomic commit point.
        temporary = self.journal.with_suffix('.tmp')
        temporary.write_text(json.dumps(state))
        temporary.replace(self.journal)
        self.state = state

    def restore(self):
        if lease := self.state['lease']:
            self._save({'sleep_disabled': lease['previous_sleep_disabled'], 'lease': None})

    def expire(self):
        if (lease := self.state['lease']) and _lease_clock() >= lease['deadline']:
            self.restore()

    def status(self):
        lease = self.state['lease']
        return {'active': lease is not None, 'lease_id': lease['id'] if lease else None,
                'sleep_disabled': self.state['sleep_disabled']}

    def operate(self, operation):
        self.expire()
        kind = operation['type']
        lease = self.state['lease']
        if kind == 'status':
            return self.status()
        lease_id = str(uuid.UUID(operation['lease_id']))
        if kind == 'release' and (not lease or lease['id'] == lease_id):
            self.restore()
        elif kind in {'acquire', 'renew'}:
            seconds = operation['ttl_seconds']
            if type(seconds) is not int or not 1 <= seconds <= WATCHDOG_SECONDS:
                raise ValueError('invalid heartbeat window')
            now = _lease_clock()
            if kind == 'acquire':
                if lease or self.state['sleep_disabled'] != 0:
                    raise ValueError('another lease or setting holds sleep disabled')
                end = datetime.fromisoformat(operation['hard_expires_at'])
                duration = (end - datetime.now(timezone.utc)).total_seconds()
                if not 0 < duration <= MAX_MINUTES * 60:
                    raise ValueError('invalid hard deadline')
                lease = {'id': lease_id, 'hard_deadline': now + duration,
                         'previous_sleep_disabled': self.state['sleep_disabled']}
            elif not lease or lease['id'] != lease_id:
                raise ValueError('lease owner mismatch')
            self._save({'sleep_disabled': 1, 'lease': {**lease, 'deadline': min(now + seconds, lease['hard_deadline'])}})
        else:
            raise ValueError('unsupported operation or lease owner')
        return self.status()


def _watchdog(connection, journal):
    with connection, journal.with_suffix('.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        backend = SimulatedLid(journal)
        try:
            while True:
                backend.expire()
                if not connection.poll(.25):
                    continue
                raw = connection.recv_bytes(LIMIT)
                try:
                    request = json.loads(raw)
                except ValueError:
                    break
                if not isinstance(request, dict):
                    break
                reply = {'protocol': PROTOCOL, 'request_id': request.get('request_id')}
                try:
                    if request['protocol'] != PROTOCOL:
                        raise ValueError('protocol mismatch')
                    reply.update(ok=True, status=backend.operate(request['operation']))
                except (KeyError, ValueError, TypeError):
                    reply.update(ok=False)
                connection.send_bytes(json.dumps(reply).encode())
        except (EOFError, OSError):
            pass
        finally:
            backend.restore()


class PreviewPower:
    def __init__(self, connection, sample):
        self.connection = connection
        self._sample = sample
        self.lock = threading.Lock()

    def sample(self):
        reading = self._sample()
        if reading is None:
            raise OSError('simulated sensor unavailable')
        return reading

    def call(self, kind, **fields):
        request_id = str(uuid.uuid4())
        request = {'protocol': PROTOCOL, 'request_id': request_id, 'operation': {'type': kind, **fields}}
        with self.lock:
            try:
                self.connection.send_bytes(json.dumps(request).encode())
                if not self.connection.poll(3):
                    raise OSError('watchdog timed out')
                reply = json.loads(self.connection.recv_bytes(LIMIT))
                if (not isinstance(reply, dict) or reply['protocol'] != PROTOCOL
                        or reply['request_id'] != request_id):
                    raise OSError('watchdog reply mismatch')
            except (EOFError, KeyError, ValueError, OSError) as exc:
                self.connection.close()
                raise OSError('watchdog disconnected') from exc
            if reply.get('ok') is not True:
                raise OSError('watchdog rejected request')
            status = reply.get('status')
            if not isinstance(status, dict) or type(status.get('active')) is not bool:
                self.connection.close()
                raise OSError('invalid watchdog status')
            return status

    def acquire(self, seconds, *, duration_seconds):
        lease_id = str(uuid.uuid4())
        limit = datetime.now(timezone.utc) + timedelta(seconds=duration_seconds)
        self.call('acquire', lease_id=lease_id, ttl_seconds=seconds, hard_expires_at=limit.isoformat(),
                  reason='ORRERY closed-display simulation')
        return lease_id

    def active(self, handle):
        status = self.call('status')
        return status['active'] is True and status['lease_id'] == handle and status['sleep_disabled'] == 1

    def renew(self, handle, seconds):
        self.call('renew', lease_id=handle, ttl_seconds=seconds)

    def release(self, handle):
        status = self.call('release', lease_id=handle, reason='ORRERY simulation stopped')
        if status['active'] or status['sleep_disabled'] != 0:
            raise OSError('simulation restore unconfirmed')


@contextmanager
def preview_power(journal, sample):
    context = multiprocessing.get_context('spawn')
    parent, child = context.Pipe()
    watchdog = context.Process(target=_watchdog, args=(child, journal))
    try:
        watchdog.start()
        child.close()
        yield PreviewPower(parent, sample)
    finally:
        parent.close()
        child.close()
        if watchdog.pid is not None:
            watchdog.join(timeout=4)
            if watchdog.is_alive():
                watchdog.terminate()
                watchdog.join()


class PreviewHandler(BaseHTTPRequestHandler):
    timeout = 4

    def _reply(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def _admit(self):
        host = f'127.0.0.1:{self.server.server_port}'
        if (self.headers.get_all('Host') != [host] or self.headers.get_all('Origin') != [f'http://{host}']
                or self.headers.get('Sec-Fetch-Site', '') not in {'', 'none', 'same-origin'}):
            self._reply(403, {'error': 'local_browser_required'})
            return False
        if self.path != ROUTE:
            self._reply(404, {'error': 'not_found'})
            return False
        return True

    def _result(self, state):
        if state['mode'] == 'idle':
            state['mode'] = 'closed'
        elif state['mode'] == 'off':
            try:
                status = self.server.travel.power.call('status')
                if status['active'] or status.get('sleep_disabled') != 0:
                    raise OSError('simulation restore unconfirmed')
            except OSError:
                state.update(mode='unknown', assertion_active=None, reason='release_unconfirmed')
        self._reply(200 if state['ok'] else 409, {**state, 'closed_display_preview': True})

    def do_GET(self):
        if self._admit():
            self._result(self.server.travel.status())

    def do_POST(self):
        if not self._admit():
            return
        lengths = self.headers.get_all('Content-Length', [])
        try:
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                    or len(lengths[0]) > 3 or not 0 < int(lengths[0]) <= 128
                    or self.headers.get('Transfer-Encoding') is not None
                    or len(self.headers.get_all('Content-Type', [])) != 1
                    or self.headers.get_content_type() != 'application/json'):
                raise ValueError('invalid body')
            body = json.loads(self.rfile.read(int(lengths[0])))
        except (ValueError, RecursionError):
            body = None
        if body == {'mode': 'off'}:
            self._result(self.server.travel.stop())
        elif isinstance(body, dict) and set(body) == {'mode', 'minutes'} and body['mode'] == 'closed':
            self._result(self.server.travel.start(body['minutes']))
        else:
            self._reply(400, {'error': 'invalid_request'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--battery', type=int, choices=range(101), default=74, metavar='PERCENT')
    parser.add_argument('--thermal', type=int, choices=range(4), default=0)
    args = parser.parse_args()
    directory = Path.home() / '.orrery-closed-display-preview'
    directory.mkdir(mode=0o700, exist_ok=True)
    with preview_power(directory / 'settings.json', lambda: ('battery', args.battery, args.thermal)) as power:
        try:
            power.call('status')  # wait for journal recovery before serving requests
        except OSError:
            parser.exit(1, 'Could not open the simulation journal. Check for another running preview.\n')
        with ThreadingHTTPServer(('127.0.0.1', 0), PreviewHandler) as server:
            server.travel = TravelMode(power, lambda: True)  # a synthetic live agent
            print(f'Closed-display simulator at http://127.0.0.1:{server.server_port}', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == '__main__':
    main()
