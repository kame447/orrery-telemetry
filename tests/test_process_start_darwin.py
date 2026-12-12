"""The macOS birth observation must match the ps value stored in target proofs."""
import errno
import importlib.util
import locale
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='macOS proc_pidinfo')
source = Path(__file__).resolve().parents[1] / 'bin/lib/process_observation.py'
spec = importlib.util.spec_from_file_location('process_observation', source)
obs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(obs)


def ps_start(pid):
    result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'lstart='],
                            env=dict(os.environ, LC_ALL='C'), capture_output=True, text=True)
    if result.returncode == 1 and not result.stderr:
        return 'absent'
    assert result.returncode == 0 and result.stdout.strip()
    return result.stdout.strip()


@pytest.mark.parametrize('zone,language', [
    ('UTC', 'C'), ('Asia/Tokyo', 'ja_JP.UTF-8'), ('America/New_York', 'fr_FR.UTF-8'),
])
def test_birth_matches_real_ps_in_local_timezone(monkeypatch, zone, language):
    saved_locale = locale.setlocale(locale.LC_TIME)
    try:
        with monkeypatch.context() as env:
            env.setenv('PATH', '/bin:/usr/bin')
            env.setenv('LC_ALL', language)
            env.setenv('TZ', zone)
            time.tzset()
            locale.setlocale(locale.LC_TIME, language)
            expected = ps_start(os.getpid())
            assert obs.process_start(os.getpid()) == expected
            if obs._darwin_bsd_reader()(os.getpid()) is None:
                pytest.skip('current sandbox requires ps')
            assert obs._darwin_start(os.getpid()) == expected
            env.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected ps'))
            assert obs.process_start(os.getpid()) == expected
    finally:
        time.tzset()
        locale.setlocale(locale.LC_TIME, saved_locale)


def test_exiting_and_reaped_child_use_original_result(monkeypatch):
    monkeypatch.setenv('PATH', '/bin:/usr/bin')
    with subprocess.Popen(['/usr/bin/true']) as child:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = subprocess.check_output(
                ['/bin/ps', '-p', str(child.pid), '-o', 'state='], text=True, timeout=2,
            )
            if state.strip().startswith('Z'):
                break
            time.sleep(0.01)
        else:
            pytest.fail('child did not enter the zombie state before reaping')
        assert obs._darwin_start(child.pid) is None
        assert obs.process_start(child.pid) == ps_start(child.pid)
    assert obs.process_start(child.pid) == ps_start(child.pid) == 'absent'


def test_permission_denial_uses_real_ps(monkeypatch):
    def denied(pid):
        raise PermissionError(errno.EPERM, 'proc_pidinfo')

    monkeypatch.setenv('PATH', '/bin:/usr/bin')
    monkeypatch.setattr(obs, '_darwin_bsd_reader', lambda: denied)
    assert obs.process_start(os.getpid()) == ps_start(os.getpid())


def test_single_digit_day_keeps_ps_space_padding(monkeypatch):
    pid = os.getpid()
    info = obs._darwin_bsd_reader()(pid)
    if info is None:
        pytest.skip('current sandbox requires ps')
    info.start_sec = 1704196800  # 2024-01-02 12:00 UTC
    try:
        with monkeypatch.context() as env:
            env.setenv('TZ', 'UTC')
            env.setattr(obs, '_darwin_bsd_reader', lambda: lambda requested: info)
            time.tzset()
            assert obs._darwin_start(pid) == 'Tue Jan  2 12:00:00 2024'
    finally:
        time.tzset()


def test_reused_pid_is_observed_again(monkeypatch):
    # Two real kernel birth records and ps strings; present both generations
    # under a fixed PID without exhausting the shared machine's PID namespace.
    pid = os.getpid()
    first = obs._darwin_bsd_reader()(pid)
    if first is None:
        pytest.skip('current sandbox requires ps')
    previous = ps_start(pid)
    time.sleep(max(0, first.start_sec + 1.01 - time.time()))
    with subprocess.Popen([sys.executable, '-c', 'import sys; print("ready", flush=True); sys.stdin.read()'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline() == 'ready\n'
            second = obs._darwin_bsd_reader()(child.pid)
            current = ps_start(child.pid)
        finally:
            child.stdin.close()
    assert previous != current
    second.pid = pid
    readings = iter([first, second])
    monkeypatch.setenv('PATH', '/bin:/usr/bin')
    monkeypatch.setattr(obs, '_darwin_bsd_reader', lambda: lambda requested: next(readings))
    assert obs.process_start(pid) == previous
    assert obs.process_start(pid) == current


def test_configured_ps_is_respected(monkeypatch, tmp_path):
    ps = tmp_path / 'ps'
    ps.write_text('#!/bin/sh\necho custom-birth\n')
    ps.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path))
    assert obs.process_start(os.getpid()) == 'custom-birth'
