"""A local, unprivileged idle-sleep lease. Closed-display mode is unavailable."""

from __future__ import annotations

import ctypes as C
import math
import os
import plistlib
import subprocess
import sys
import threading
import time


DEFAULT_MINUTES = 60
MAX_MINUTES = 120
CHECK_SECONDS = 4
WATCHDOG_SECONDS = 16


def _lease_clock():
    # Darwin's CLOCK_MONOTONIC advances through sleep, including forced sleep.
    return time.clock_gettime(time.CLOCK_MONOTONIC) if sys.platform == 'darwin' else time.monotonic()


class MacPower:
    """Own the same public IOKit assertion type as caffeinate -i."""

    def __init__(self):
        if sys.platform != "darwin" or os.geteuid() == 0:
            raise OSError("unprivileged macOS required")
        self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.io = C.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        ptr, uint = C.c_void_p, C.c_uint32
        for owner, name, restype, args in (
            (self.cf, "CFStringCreateWithCString", ptr, (ptr, C.c_char_p, uint)),
            (self.cf, "CFNumberCreate", ptr, (ptr, C.c_long, ptr)),
            (self.cf, "CFNumberGetValue", C.c_bool, (ptr, C.c_long, ptr)),
            (self.cf, "CFDictionaryGetValue", ptr, (ptr, ptr)),
            (self.cf, "CFRelease", None, (ptr,)),
            (self.io, "IOPMAssertionCreateWithDescription", C.c_int,
             (ptr, ptr, ptr, ptr, ptr, C.c_double, ptr, C.POINTER(uint))),
            (self.io, "IOPMAssertionCopyProperties", ptr, (uint,)),
            (self.io, "IOPMAssertionSetProperty", C.c_int, (uint, ptr, ptr)),
            (self.io, "IOPMAssertionRelease", C.c_int, (uint,)),
        ):
            function = getattr(owner, name)
            function.restype, function.argtypes = restype, args
        self.kind = self._string(b"PreventUserIdleSystemSleep")
        self.name = self._string(b"ORRERY Travel Mode")
        self.timeout_action = self._string(b"TimeoutActionRelease")
        self.timeout_key = self._string(b"TimeoutSeconds")
        self.level_key = self._string(b"AssertLevel")

    def _string(self, value):
        result = self.cf.CFStringCreateWithCString(None, value, 0x08000100)
        if not result:
            raise OSError("IOKit string unavailable")
        return result

    @staticmethod
    def sample():
        battery = plistlib.loads(subprocess.check_output(
            ["/usr/sbin/ioreg", "-a", "-r", "-c", "AppleSmartBattery"],
            timeout=2, stderr=subprocess.DEVNULL,
        ))
        if len(battery) != 1:
            raise ValueError("battery observation unavailable")
        row = battery[0]
        current, maximum, ac = row["CurrentCapacity"], row["MaxCapacity"], row["ExternalConnected"]
        if (type(current) is not int or type(maximum) is not int
                or not 0 <= current <= maximum or maximum == 0 or type(ac) is not bool):
            raise ValueError("invalid battery observation")
        thermal = int(subprocess.check_output(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e",
             "ObjC.import('Foundation'); $.NSProcessInfo.processInfo.thermalState"],
            timeout=2, stderr=subprocess.DEVNULL,
        ))
        if thermal not in (0, 1, 2, 3):
            raise ValueError("invalid thermal observation")
        return ("ac" if ac else "battery", 100 * current // maximum, thermal)

    def acquire(self, seconds, *, duration_seconds):
        handle = C.c_uint32()
        if self.io.IOPMAssertionCreateWithDescription(
                self.kind, self.name, None, None, None, min(seconds, duration_seconds),
                self.timeout_action, C.byref(handle)):
            raise OSError("idle assertion refused")
        return handle.value

    def active(self, handle):
        properties = self.io.IOPMAssertionCopyProperties(handle)
        if not properties:
            return False
        try:
            level = self.cf.CFDictionaryGetValue(properties, self.level_key)
            value = C.c_int()
            return bool(level and self.cf.CFNumberGetValue(level, 9, C.byref(value)) and value.value == 255)
        finally:
            self.cf.CFRelease(properties)

    def renew(self, handle, seconds):
        number = self.cf.CFNumberCreate(None, 9, C.byref(C.c_int(seconds)))
        if not number:
            raise OSError("timeout unavailable")
        try:
            if self.io.IOPMAssertionSetProperty(handle, self.timeout_key, number):
                raise OSError("watchdog renewal refused")
        finally:
            self.cf.CFRelease(number)

    def release(self, handle):
        if self.io.IOPMAssertionRelease(handle):
            raise OSError("idle assertion release unconfirmed")


class TravelMode:
    def __init__(self, power, live_agents, *, now=_lease_clock, watch=True):
        self.power, self.live_agents, self.now = power, live_agents, now
        self.watch = watch
        self.lock = threading.Lock()
        self.handle = None
        self.starting = False
        self.generation = 0
        self.deadline = self.watchdog = 0
        self.last_power = (None, None, None)
        self.reason = "off" if power is not None else "unsupported_host"

    def _observe(self):
        sample = (None, None, None)
        try:
            sample = self.power.sample()
            source, battery, thermal = sample
            if battery <= 20:
                return sample, "low_battery"
            if thermal >= 2:
                return sample, "thermal_pressure"
            return sample, None if self.live_agents() else "no_live_agents"
        except Exception:
            return sample, "observation_failed"

    def _release(self, reason):
        self.reason = reason
        if self.handle is None:
            return
        try:
            self.power.release(self.handle)
        except OSError:
            try:
                released = self.now() >= self.watchdog and not self.power.active(self.handle)
            except OSError:
                released = False
            if not released:
                return
        self.handle = None

    def _view(self, ok=True):
        now = self.now()
        active = self.handle is not None and self.reason is None and now < min(self.watchdog, self.deadline)
        unknown = self.handle is not None and not active
        return {
            "ok": ok, "available": self.power is not None,
            "mode": "idle" if active else "unknown" if unknown else "off",
            "assertion_active": None if unknown else active,
            "reason": ("release_unconfirmed" if self.reason else "watchdog_unconfirmed") if unknown else self.reason,
            "remaining_seconds": math.ceil(self.deadline - now) if active else None,
            "power_source": self.last_power[0], "battery_percent": self.last_power[1],
            "default_minutes": DEFAULT_MINUTES, "max_minutes": MAX_MINUTES,
            "closed_display_supported": False,
        }

    def status(self):
        with self.lock:
            if self.handle is not None and self.reason is not None:
                self._release(self.reason)
            if self.handle is not None and self.reason is None:
                try:
                    now = self.now()
                    if now >= min(self.watchdog, self.deadline):
                        self._release("expired" if now >= self.deadline else "watchdog_expired")
                    elif not self.power.active(self.handle):
                        self._release("assertion_unconfirmed")
                except OSError:
                    self._release("assertion_unconfirmed")
            needs_sample = self.power is not None and self.handle is None and not self.starting
            generation = self.generation
        if needs_sample:
            try:
                sample = self.power.sample()
            except Exception:
                sample = (None, None, None)
        with self.lock:
            if needs_sample and generation == self.generation and self.handle is None:
                self.last_power = sample
            return self._view()

    def start(self, minutes):
        with self.lock:
            if self.power is None:
                return self._view(False)
            if self.handle is not None or self.starting:
                return {**self._view(False), "error": "lease_exists"}
            if type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES:
                return {**self._view(False), "error": "invalid_duration"}
            self.generation += 1
            generation = self.generation
            self.starting = True
            observation_deadline = self.now() + WATCHDOG_SECONDS - CHECK_SECONDS
        sample, reason = self._observe()
        with self.lock:
            if generation != self.generation:
                return {**self._view(False), "error": "start_cancelled"}
            self.starting = False
            if self.now() >= observation_deadline:
                reason = "observation_failed"
            self.last_power, self.reason = sample, reason
            if self.reason is not None:
                return self._view(False)
            try:
                # Start the monitor before acquiring a handle that may need
                # release retries even if the first verification fails.
                if self.watch:
                    threading.Thread(target=self._watch, args=(generation,), daemon=True).start()
                self.handle = self.power.acquire(WATCHDOG_SECONDS, duration_seconds=minutes * 60)
                now = self.now()
                self.deadline = now + minutes * 60
                self.watchdog = now + WATCHDOG_SECONDS
                if not self.power.active(self.handle):
                    raise OSError("idle assertion unconfirmed")
            except (OSError, RuntimeError):
                self._release("assertion_unconfirmed")
                return self._view(False)
            return self._view()

    def stop(self):
        with self.lock:
            if self.starting:
                self.generation += 1
                self.starting = False
            self._release("stopped" if self.power is not None else "unsupported_host")
            return self._view(self.handle is None)

    def _check(self, generation):
        with self.lock:
            if self.handle is None or generation != self.generation:
                return False
            now = self.now()
            if self.reason is not None or now >= min(self.deadline, self.watchdog):
                self._release(self.reason or ("expired" if now >= self.deadline else "watchdog_expired"))
                return self.handle is not None
        sample, reason = self._observe()
        with self.lock:
            if self.handle is None or generation != self.generation:
                return False
            self.last_power = sample
            now = self.now()
            if self.reason is not None or reason or now >= min(self.deadline, self.watchdog):
                self._release(self.reason or reason or ("expired" if now >= self.deadline else "watchdog_expired"))
                return self.handle is not None
            try:
                if not self.power.active(self.handle):
                    raise OSError("idle assertion unconfirmed")
                now = self.now()
                if now >= self.watchdog:
                    self._release("watchdog_expired")
                    return self.handle is not None
                seconds = math.floor(min(WATCHDOG_SECONDS, self.deadline - now))
                if seconds < 1:
                    self._release("expired")
                    return self.handle is not None
                self.power.renew(self.handle, seconds)
                self.watchdog = now + seconds
            except OSError:
                self._release("assertion_unconfirmed")
            return self.handle is not None

    def _watch(self, generation):
        while True:
            time.sleep(CHECK_SECONDS)
            if not self._check(generation):
                return
