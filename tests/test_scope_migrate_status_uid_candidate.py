import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from bin.lib import scope_migrate_checks as checks


@pytest.mark.parametrize("owner,uid_line,expected", [
    (0, lambda u: f"Uid:\t{u}\t{u}\t{u}\t{u}\n", "current"),
    (1, lambda u: f"Uid:\t{u+1}\t{u}\t{u+1}\t{u}\n", "unknown"),
    (1, lambda u: f"Uid:\t{u+1}\t{u+1}\t{u+1}\t{u+1}\n", "other"),
    (1, lambda u: "Uid:\t1\t2\n", "unknown"),
    (1, lambda u: None, "unknown"),
    (1, lambda u: "Uid:\t1\t1\t1\t1\nUid:\t2\t2\t2\t2\n", "unknown"),
])
def test_proc_status_ownership(monkeypatch, tmp_path, owner, uid_line, expected):
    uid = os.getuid()
    proc = tmp_path / "proc"
    entry = proc / "61001"
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(b"")
    (entry / "stat").write_text("61001 (name) S 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 10\n")
    value = uid_line(uid)
    if value is not None:
        (entry / "status").write_text(value)

    original_stat = Path.stat
    def stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == entry:
            return SimpleNamespace(st_uid=uid + owner + 1)
        return result

    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == "/proc" or str(value).startswith("/proc/"):
            return proc / value.relative_to("/proc")
        return value

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(checks, "Path", fixture_path)
    rows = checks._read_proc_processes()
    observed = {"current": uid, "other": uid+1, "unknown": None}[expected]
    assert rows == [(61001, observed, None)]
    assert checks.legacy_mail_loops(tmp_path, processes=rows)["verified"] is (expected == "other")
    monkeypatch.setattr(checks, "_process_table", lambda: rows)
    assert checks.inspect_dashboard_runtime(tmp_path)["process_unverified"] is (expected != "other")


def test_linux_supervisor_uid_requires_process_credentials(monkeypatch, tmp_path):
    entry = tmp_path / "61001"
    entry.mkdir()
    status = entry / "status"
    uid = os.getuid()
    monkeypatch.setattr(checks.sys, "platform", "linux")
    monkeypatch.setattr(checks, "Path", lambda *parts: entry)
    status.write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    assert checks._process_uid(61001) == uid
    status.write_text(f"Uid:\t{uid}\t{uid+1}\t{uid}\t{uid+1}\n")
    assert checks._process_uid(61001) is None
    status.unlink()
    assert checks._process_uid(61001) is None


def test_linux_uid_changes_during_scan(monkeypatch, tmp_path):
    proc = tmp_path / "proc"
    entry = proc / "61001"
    entry.mkdir(parents=True)
    (entry / "stat").write_text("61001 (name) S 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 10\n")
    monkeypatch.setattr(checks, "Path", lambda *parts: proc)
    observations = iter([os.getuid()+1, os.getuid()])
    monkeypatch.setattr(checks, "_proc_status_uid", lambda entry: next(observations))
    monkeypatch.setattr(checks, "_read_proc_arguments", lambda pid: ["/bin/sleep", "1"])
    assert checks._read_proc_processes() == [(61001, None, ["/bin/sleep", "1"])]


@pytest.mark.parametrize("argv,mail_verified,dashboard_unverified", [
    # xdg-desktop-portal keeps this setuid helper running on desktop Linux.
    (["fusermount3", "-o", "rw,auto_unmount", "--", "/run/user/1000/doc"], True, False),
    (["/bin/bash", "HOME/mail-service/run-agentstack-mail.sh"], False, False),
    (["/usr/bin/python3", "HOME/dashboard/service_runner.py"], True, True),
    (["/usr/bin/python3", "HOME/dashboard/server.py"], True, True),
])
def test_mixed_owner_process_blocks_only_when_it_runs_this_install(
        monkeypatch, tmp_path, argv, mail_verified, dashboard_unverified):
    home = tmp_path / "stack"
    argv = [part.replace("HOME", str(home)) for part in argv]
    uid = os.getuid()
    proc = tmp_path / "proc"
    entry = proc / "61001"
    entry.mkdir(parents=True)
    (entry / "status").write_text(f"Uid:\t{uid}\t{uid+1}\t{uid+1}\t{uid+1}\n")
    (entry / "stat").write_text("61001 (name) S 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 10\n")
    (entry / "cmdline").write_bytes(b"".join(part.encode() + b"\0" for part in argv))

    def fixture_path(*parts):
        value = Path(*parts)
        if str(value) == "/proc" or str(value).startswith("/proc/"):
            return proc / value.relative_to("/proc")
        return value

    monkeypatch.setattr(checks, "Path", fixture_path)
    rows = checks._read_proc_processes()
    assert rows == [(61001, None, argv)]
    monkeypatch.setattr(checks, "_process_table", lambda **kwargs: rows)
    assert checks.legacy_mail_loops(home)["verified"] is mail_verified
    assert checks.inspect_dashboard_runtime(home)["process_unverified"] is dashboard_unverified
