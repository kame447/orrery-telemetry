import pytest
from bin.lib import scope_migrate_checks as checks

@pytest.mark.parametrize("child,parent,expected", [
    ("darwin:Sun Dec  6 05:00:01 2026", "darwin:Sun Dec  6 05:00:00 2026", True),
    ("darwin:Sun Dec  6 05:00:00 2026", "darwin:Sun Dec  6 05:00:00 2026", True),
    ("darwin:Sun Dec  6 04:59:59 2026", "darwin:Sun Dec  6 05:00:00 2026", False),
    ("darwin:invalid", "darwin:Sun Dec  6 05:00:00 2026", False),
    ("linux:101", "linux:100", True),
    ("linux:99", "linux:100", False),
    ("linux:invalid", "linux:100", False),
    ("darwin:Sun Dec  6 05:00:00 2026", "linux:100", False),
    (None, "darwin:Sun Dec  6 05:00:00 2026", False),
])
def test_birth_order(child, parent, expected):
    assert checks._birth_not_before(child, parent) is expected

def test_older_child_is_not_exempt(tmp_path, monkeypatch):
    script = tmp_path / "run-agentstack-mail.sh"
    script.touch()
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: 61000)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "darwin:Sun Dec  6 04:59:59 2026")
    monkeypatch.setattr(checks, "_is_log_runner_supervisor", lambda *a: "darwin:Sun Dec  6 05:00:00 2026")
    import os
    result = checks.legacy_mail_loops(tmp_path, current_runners=[str(script)],
        current_pids=[61000], current_supervisor_pid=61000,
        processes=[(61001, os.getuid(), ["/bin/bash", str(script)])])
    assert result["verified"]
    assert [row["pid"] for row in result["loops"]] == [61001]

@pytest.mark.parametrize("child,parent", [
    ("linux:-1", "linux:-2"),
    ("linux:+101", "linux:100"),
    ("linux: 101", "linux:100"),
    ("linux:101", "linux:1_00"),
])
def test_linux_rejects_non_proc_stat_tick(child, parent):
    assert checks._birth_not_before(child, parent) is False
