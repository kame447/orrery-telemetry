"""Uninstalled macOS helper core for an authenticated local broker."""

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import errno
import fcntl
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import threading
import uuid

from .travel_mode import CHECK_SECONDS, MAX_MINUTES, WATCHDOG_SECONDS, MacPower, _lease_clock


class RecoveryBlocked(OSError):
    """Recovery requires an administrator to inspect the retained state."""


class MacSleepSetting:
    def __init__(self, run):
        self.run = run

    def _pmset(self, *args):
        try:
            return self.run(['/usr/bin/pmset', *args], check=True, capture_output=True,
                            text=True, timeout=2, env={'LC_ALL': 'C'}).stdout
        except subprocess.SubprocessError as exc:
            raise OSError('macOS sleep setting operation failed') from exc

    def read(self):
        lines = [line.split() for line in self._pmset('-g').splitlines()]
        try:
            start = lines.index(['System-wide', 'power', 'settings:']) + 1
        except ValueError:
            raise OSError('system-wide macOS power settings unavailable') from None
        profile = ['Currently', 'in', 'use:']
        end = lines.index(profile, start) if profile in lines[start:] else len(lines)
        rows = [line[1:] for line in lines[start:end] if line and line[0].lower() == 'sleepdisabled']
        if rows in ([['0']], [['1']]):
            return int(rows[0][0])
        # Only an observed system-wide section can establish that the key is absent.
        if not rows and any(len(line) == 2 and line[0] == 'sleep' and line[1].isdecimal()
                            for line in lines[end + 1:]):
            return 0
        raise OSError('unrecognized macOS sleep setting')

    def write_verified(self, disabled):
        self._pmset('-a', 'disablesleep', '1' if disabled else '0')
        if self.read() != int(disabled):
            raise OSError('macOS sleep setting could not be confirmed')


@dataclass(frozen=True)
class Lease:
    uid: int
    id: uuid.UUID
    deadline: float


class ClosedDisplayHelper:
    def __init__(self, journal, setting, sample, *, now=_lease_clock):
        self.journal, self.setting, self.sample, self.now = journal, setting, sample, now
        self.lock = threading.Lock()
        self.lease = None
        self.heartbeat = 0
        self.monitor_failed = False
        self.restore()

    def _record_baseline(self):
        temporary = self.journal.with_suffix('.tmp')
        with temporary.open('w') as file:
            file.write('0\n')
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.journal)
        directory = os.open(self.journal.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _restore(self):
        self.lease = None
        try:
            baseline = self.journal.read_bytes()
        except FileNotFoundError:
            return
        if baseline != b'0\n':
            raise RecoveryBlocked('unrecognized recovery journal')
        if self.setting.read() != 0:
            self.setting.write_verified(False)
        self.journal.unlink()

    def restore(self):
        with self.lock:
            self._restore()

    def retire(self):
        """Stop admitting leases before attempting emergency recovery."""
        with self.lock:
            self.monitor_failed = True
            self._restore()

    def _check_conditions(self):
        try:
            source, battery, thermal = self.sample()
        except Exception as exc:
            raise OSError('power or thermal observation failed') from exc
        if (source not in ('ac', 'battery') or type(battery) is not int or not 20 < battery <= 100
                or type(thermal) is not int or thermal not in (0, 1)):
            raise OSError('battery or thermal state does not allow a closed-display lease')

    def acquire(self, uid, seconds):
        if type(uid) is not int or uid <= 0 or type(seconds) is not int or not 60 <= seconds <= MAX_MINUTES * 60:
            raise ValueError('invalid lease owner or duration')
        with self.lock:
            if self.monitor_failed:
                raise OSError('closed-display watchdog unavailable')
            self._check_conditions()
            if self.journal.exists() or self.setting.read() != 0:
                raise OSError('an existing sleep override or pending restore owns the setting')
            self._record_baseline()
            now = self.now()
            try:
                self.setting.write_verified(True)
            except OSError:
                self._restore()
                raise
            self.lease = Lease(uid, uuid.uuid4(), now + seconds)
            self.heartbeat = min(now + WATCHDOG_SECONDS, self.lease.deadline)
            return self.lease.id

    def _owned(self, uid, handle):
        if self.lease is None or (self.lease.uid, self.lease.id) != (uid, handle):
            raise PermissionError('lease owner mismatch')

    def renew(self, uid, handle):
        with self.lock:
            self._owned(uid, handle)
            now = self.now()
            if now >= self.heartbeat:
                self._restore()
                raise OSError('lease expired')
            self.heartbeat = min(now + WATCHDOG_SECONDS, self.lease.deadline)

    def active(self, uid, handle):
        with self.lock:
            self._owned(uid, handle)
            return self.now() < self.heartbeat and self.setting.read() == 1

    def settled(self):
        with self.lock:
            return self.lease is None and not self.journal.exists() and self.setting.read() == 0

    def release(self, uid, handle):
        with self.lock:
            self._owned(uid, handle)
            self._restore()

    def tick(self):
        with self.lock:
            if self.lease is not None and self.now() < self.heartbeat:
                try:
                    self._check_conditions()
                    if self.setting.read() == 0 and self.now() < self.heartbeat:
                        self.setting.write_verified(True)
                    if self.now() < self.heartbeat:
                        return
                except OSError:
                    pass
            self._restore()


# IOKit posts kIOPSNotifyPowerSource through notifyd when AC and battery switch.
POWER_SOURCE_NOTICE = b'com.apple.system.powersources.source'


@contextmanager
def power_source_notice(lib=None):
    """Yield a descriptor that becomes readable on a power-source change, or None."""
    try:
        lib = lib or ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        register, cancel = lib.notify_register_file_descriptor, lib.notify_cancel
        register.argtypes = (ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int,
                             ctypes.POINTER(ctypes.c_int))
        register.restype = ctypes.c_uint32
        cancel.argtypes, cancel.restype = (ctypes.c_int,), ctypes.c_uint32
        fd, token = ctypes.c_int(-1), ctypes.c_int(0)
        registered = register(POWER_SOURCE_NOTICE, ctypes.byref(fd), 0, ctypes.byref(token)) == 0
    except (OSError, AttributeError):
        registered = False
    if not registered:
        # The fixed CHECK_SECONDS poll still observes the switch.
        yield None
        return
    try:
        os.set_blocking(fd.value, False)
    except OSError:
        cancel(token.value)
        yield None
        return
    try:
        yield fd.value
    finally:
        cancel(token.value)


def _watch(helper, stop_fd, notice_fd, on_failure, stopping):
    while True:
        watched = [stop_fd] if notice_fd is None else [stop_fd, notice_fd]
        try:
            ready = select.select(watched, [], [], CHECK_SECONDS)[0]
        except (OSError, ValueError):
            if notice_fd is not None:
                # Notifications are optional; never lose the periodic safety poll.
                notice_fd = None
                continue
            break
        if stop_fd in ready:
            if stopping.is_set():
                return
            break
        if notice_fd in ready:
            # Bound the read even if notifications are arriving continuously.
            # EOF, failed reads and spurious readiness fall back to polling.
            try:
                if not os.read(notice_fd, 4096):
                    notice_fd = None
            except OSError:
                notice_fd = None
        try:
            helper.tick()
        except RecoveryBlocked as exc:
            on_failure(exc)
            return
        except OSError:
            # Leave the recovery journal intact for the next tick.
            continue

    # An unexpected wakeup or a failed select on the mandatory control pipe
    # ends lease admission and attempts recovery before notifying the broker.
    try:
        helper.retire()
    except OSError as exc:
        on_failure(exc)
    else:
        on_failure(OSError('closed-display watchdog control unavailable'))


@contextmanager
def open_mac_closed_display_helper(on_failure):
    """Construct only in the root broker, after service-level authentication setup."""
    if sys.platform != 'darwin' or os.geteuid() != 0:
        raise PermissionError('a privileged macOS broker is required')
    directory = Path('/var/db/orrery-closed-display')
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError as exc:
        raise RecoveryBlocked('the recovery path is not a directory') from exc
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise RecoveryBlocked('the recovery directory must be private and root-owned')
    with (directory / 'helper.lock').open('a') as lock, power_source_notice() as notice:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        helper = ClosedDisplayHelper(directory / 'restore', MacSleepSetting(subprocess.run), MacPower.sample)
        stop_read, stop_write = os.pipe()
        stopping = threading.Event()
        monitor = threading.Thread(target=_watch, args=(helper, stop_read, notice, on_failure, stopping),
                                   name='closed-display-watchdog', daemon=True)
        monitor.start()
        try:
            yield helper
        finally:
            # Only context teardown makes EOF an intentional stop.
            stopping.set()
            try:
                os.close(stop_write)
            except OSError as exc:
                if exc.errno != errno.EBADF:
                    raise
            finally:
                try:
                    monitor.join()
                finally:
                    try:
                        os.close(stop_read)
                    finally:
                        helper.restore()
