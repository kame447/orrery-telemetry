"""Bridge the existing local Travel Mode route to the installed signed client."""

import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import threading
import time
from uuid import UUID

if __package__:
    from .travel_mode import MAX_MINUTES, MacPower, TravelMode
else:
    from travel_mode import MAX_MINUTES, MacPower, TravelMode


CLIENT = Path('/Library/Application Support/ORRERY/ClosedDisplay/client')


class Consent:
    def __init__(self):
        self.cancelled = False
        self.lock = threading.Lock()

    def cancel(self):
        with self.lock:
            self.cancelled = True

    def commit(self, send):
        with self.lock:
            if self.cancelled:
                return False
            send()
            return True


class SignedClosedPower:
    sample = staticmethod(MacPower.sample)

    def __init__(self):
        self.consent = None

    def installed(self):
        if sys.platform != 'darwin' or os.geteuid() == 0:
            return False
        try:
            for directory in CLIENT.parents:
                item = directory.lstat()
                if not stat.S_ISDIR(item.st_mode) or item.st_uid != 0 or item.st_mode & 0o022:
                    return False
            item = CLIENT.lstat()
            return stat.S_ISREG(item.st_mode) and item.st_uid == 0 and not item.st_mode & 0o022
        except OSError:
            return False

    def _call(self, *args, timeout=4):
        if not self.installed():
            raise OSError('signed closed-display client is not installed')
        try:
            return subprocess.check_output([str(CLIENT), *args], stdin=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=timeout, text=True,
                                           env={'LC_ALL': 'C'}).strip()
        except subprocess.SubprocessError as exc:
            raise OSError('signed closed-display client unavailable') from exc

    def ready(self):
        try:
            return self._call('ready', timeout=1.5) == 'ready'
        except OSError:
            return False

    def settled(self):
        try:
            return self._call('settled') == 'true'
        except OSError:
            return False

    def acquire(self, seconds, *, duration_seconds):
        if self.consent.cancelled:
            raise OSError('native start was cancelled')
        if not self.installed():
            raise OSError('signed closed-display client is not installed')
        process = subprocess.Popen([str(CLIENT), 'acquire', str(duration_seconds)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={'LC_ALL': 'C'})
        try:
            deadline = time.monotonic() + 77
            while not self.consent.cancelled and time.monotonic() < deadline:
                if not select.select([process.stdout], [], [], .2)[0]:
                    continue
                if process.stdout.readline(32) != b'approved\n':
                    break

                def commit():
                    process.stdin.write(b'commit\n')
                    process.stdin.flush()

                if self.consent.commit(commit):
                    output, _ = process.communicate(timeout=12)
                    if process.returncode == 0:
                        return str(UUID(output.strip().decode('ascii')))
                break
        except (ValueError, subprocess.SubprocessError) as exc:
            raise OSError('native start was not confirmed') from exc
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()
        raise OSError('native start was cancelled or refused')

    def active(self, handle):
        return self._call('active', handle) == 'true'

    def renew(self, handle, seconds):
        if self._call('renew', handle) != 'true':
            raise OSError('native lease renewal unconfirmed')

    def release(self, handle):
        try:
            if self._call('release', handle) == 'true':
                return
        except OSError:
            pass
        if not self.settled():
            raise OSError('native lease restoration unconfirmed')


class TravelModes:
    def __init__(self, idle, native, live_agents, *, spawn=None):
        self.idle, self.native = idle, native
        self.closed = TravelMode(native, live_agents)
        self.current = idle
        self.lock = threading.Lock()
        self.pending = None
        self.idle_requests = 0
        self.spawn = spawn or (lambda job: threading.Thread(target=job, daemon=True).start())

    def _decorate(self, view):
        ready = self.native.ready()
        if self.current is self.closed and view['mode'] == 'idle':
            view.update(mode='closed')
        elif (view['mode'] == 'off' and (ready or self.current is self.closed or self.native.installed())
              and not self.native.settled()):
            view.update(ok=False, mode='unknown', assertion_active=None, reason='release_unconfirmed')
        return {**view, 'closed_display_supported': ready}

    def _status(self):
        if self.pending:
            return {**self.pending[1], 'closed_display_supported': self.native.ready()}
        return self._decorate(self.current.status())

    def status(self):
        with self.lock:
            return self._status()

    def start(self, minutes):
        with self.lock:
            if self.pending or (self.current is self.closed and self._status()['mode'] != 'off'):
                return {**self._status(), 'ok': False, 'error': 'lease_exists'}
            self.current = self.idle
            self.idle_requests += 1
        try:
            return self._decorate(self.idle.start(minutes))
        finally:
            with self.lock:
                self.idle_requests -= 1

    def start_closed(self, minutes):
        with self.lock:
            view = self._status()
            if self.pending or self.idle_requests or view['mode'] != 'off':
                return {**view, 'ok': False, 'error': 'lease_exists'}
            if not view['closed_display_supported']:
                return {**view, 'ok': False, 'error': 'closed_display_unavailable'}
            if type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES:
                return {**view, 'ok': False, 'error': 'invalid_duration'}
            consent = Consent()
            self.native.consent = consent
            self.current = self.closed
            view.update(mode='unknown', assertion_active=None, remaining_seconds=None, available=True,
                        reason='awaiting_closed_consent')
            self.pending = (consent, view)
            try:
                self.spawn(lambda: self._finish_start(consent, minutes))
            except RuntimeError:
                self.pending = None
                return {**view, 'ok': False, 'error': 'closed_display_unavailable'}
            return dict(view)

    def _finish_start(self, consent, minutes):
        try:
            self.closed.start(minutes)
        finally:
            with self.lock:
                try:
                    if consent.cancelled:
                        self.closed.stop()
                finally:
                    self.pending = None

    def stop(self):
        with self.lock:
            if self.pending:
                consent, view = self.pending
                consent.cancel()
                view['reason'] = 'release_unconfirmed'
                view['ok'] = False
                return self._status()
            return self._decorate(self.current.stop())
