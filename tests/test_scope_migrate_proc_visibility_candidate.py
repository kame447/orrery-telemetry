import os
from pathlib import Path
import shutil

import pytest

from bin.lib import scope_migrate_checks as checks


@pytest.mark.parametrize('state,argv,expected', [
    ('S', b'', [(61001, os.getuid(), None)]),
    ('S', b'not terminated', [(61001, os.getuid(), None)]),
    ('Z', b'', []),
    ('S', b'/bin/sleep\0' b'1\0', [(61001, os.getuid(), ['/bin/sleep', '1'])]),
])
def test_linux_scan_preserves_unknown_live_argv(monkeypatch, tmp_path, state, argv, expected):
    proc = tmp_path / 'proc'
    entry = proc / '61001'
    entry.mkdir(parents=True)
    (entry / 'status').write_text('Uid:\t' + '\t'.join([str(os.getuid())] * 4) + '\n')
    (entry / 'cmdline').write_bytes(argv)
    (entry / 'stat').write_text(f'61001 (name with spaces) {state} 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 10\n')
    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == '/proc' or str(value).startswith('/proc/'):
            return proc / value.relative_to('/proc')
        return value
    monkeypatch.setattr(checks, 'Path', fixture_path)
    rows = checks._read_proc_processes()
    assert rows == expected
    assert checks.legacy_mail_loops(tmp_path, processes=rows)['verified'] is not any(row[2] is None for row in expected)


def test_dashboard_cannot_prove_stopped_with_unreadable_same_uid(monkeypatch, tmp_path):
    monkeypatch.setattr(checks, '_process_table', lambda: [(61001, os.getuid(), None)])
    result = checks.inspect_dashboard_runtime(tmp_path)
    assert result['process_unverified'] is True

@pytest.mark.parametrize('stat_text,expected', [
    ('61001 (kernel thread) S 1 0 0 0 0 2097152 0 0 0 0 0 0 0 0 0 0 0 0 10\n', []),
    ('malformed', [(61001, None, None)]),
    (None, [(61001, None, None)]),
])
def test_linux_empty_argv_discard_needs_evidence(monkeypatch, tmp_path, stat_text, expected):
    proc = tmp_path / 'proc'
    entry = proc / '61001'
    entry.mkdir(parents=True)
    (entry / 'status').write_text('Uid:\t' + '\t'.join([str(os.getuid())] * 4) + '\n')
    (entry / 'cmdline').write_bytes(b'')
    if stat_text is not None:
        (entry / 'stat').write_text(stat_text)
    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == '/proc' or str(value).startswith('/proc/'):
            return proc / value.relative_to('/proc')
        return value
    monkeypatch.setattr(checks, 'Path', fixture_path)
    assert checks._read_proc_processes() == expected


def test_dashboard_ignores_unknown_other_uid(monkeypatch, tmp_path):
    monkeypatch.setattr(checks, '_process_table', lambda: [(61001, os.getuid()+1, None)])
    assert checks.inspect_dashboard_runtime(tmp_path)['process_unverified'] is False


@pytest.mark.parametrize('happens,expected,waits', [
    ('starts', [(61001, os.getuid(), ['/bin/sleep', '1'])], [0.05]),
    ('ends', [], [0.05]),
    ('stays', [(61001, os.getuid(), None)], [0.05, 0.1, 0.2]),
])
def test_linux_scan_reads_a_briefly_unreadable_process_again(monkeypatch, tmp_path, happens, expected, waits):
    proc = tmp_path / 'proc'
    entry = proc / '61001'
    entry.mkdir(parents=True)
    (entry / 'status').write_text('Uid:\t' + '\t'.join([str(os.getuid())] * 4) + '\n')
    (entry / 'cmdline').write_bytes(b'')
    (entry / 'stat').write_text('61001 (name) R 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 10\n')
    waited = []

    def sleep(delay):
        waited.append(delay)
        if happens == 'starts':
            (entry / 'cmdline').write_bytes(b'/bin/sleep\0' b'1\0')
        elif happens == 'ends':
            shutil.rmtree(entry)

    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == '/proc' or str(value).startswith('/proc/'):
            return proc / value.relative_to('/proc')
        return value

    monkeypatch.setattr(checks, 'sleep', sleep)
    monkeypatch.setattr(checks, 'Path', fixture_path)
    assert checks._read_proc_processes() == expected
    assert waited == waits
