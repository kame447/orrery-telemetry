import os
from pathlib import Path

import pytest

from bin.lib import scope_migrate_checks as checks


@pytest.mark.parametrize("error,expected", [
    (PermissionError, [(61001, None, None)]),
    (OSError, [(61001, None, None)]),
    (FileNotFoundError, []),
])
def test_linux_uid_read_failure(monkeypatch, tmp_path, error, expected):
    proc = tmp_path / "proc"
    entry = proc / "61001"
    entry.mkdir(parents=True)
    original_stat = Path.stat

    def stat(path, *args, **kwargs):
        if path == entry:
            raise error("simulated process owner lookup failure")
        return original_stat(path, *args, **kwargs)

    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == "/proc" or str(value).startswith("/proc/"):
            return proc / value.relative_to("/proc")
        return value

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(checks, "Path", fixture_path)
    assert checks._read_proc_processes() == expected


def test_unknown_uid_blocks_both_checks(monkeypatch, tmp_path):
    rows = [(61001, None, None)]
    monkeypatch.setattr(checks, "_process_table", lambda: rows)
    assert checks.legacy_mail_loops(tmp_path, processes=rows)["verified"] is False


def test_unknown_uid_blocks_dashboard(monkeypatch, tmp_path):
    monkeypatch.setattr(checks, "_process_table", lambda: [(61001, None, None)])
    assert checks.inspect_dashboard_runtime(tmp_path)["process_unverified"] is True


def test_known_other_uid_does_not_block(monkeypatch, tmp_path):
    rows = [(61001, os.getuid() + 1, None)]
    monkeypatch.setattr(checks, "_process_table", lambda: rows)
    assert checks.legacy_mail_loops(tmp_path, processes=rows)["verified"] is True
    assert checks.inspect_dashboard_runtime(tmp_path)["process_unverified"] is False
