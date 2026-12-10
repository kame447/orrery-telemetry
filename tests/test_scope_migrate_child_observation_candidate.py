import pytest
from bin.lib import scope_migrate_checks as checks

@pytest.mark.parametrize("parents,births,expected", [
    ([61000, 61000], ["linux:150", "linux:150"], []),
    ([61000, 62000], ["linux:150", "linux:150"], [61001]),
    ([61000, 61000], ["linux:150", "linux:250"], [61001]),
    ([61000, None], ["linux:150", "linux:150"], [61001]),
])
def test_child_exclusion_requires_consistent_observations(monkeypatch, tmp_path, parents, births, expected):
    runner = tmp_path / "run-agentstack-mail.sh"
    ppids = iter(parents)
    tokens = iter(births)
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: next(ppids))
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: next(tokens) if pid == 61001 else "linux:100")
    monkeypatch.setattr(checks, "_is_log_runner_supervisor", lambda *args: "linux:100")
    result = checks.legacy_mail_loops(tmp_path, current_runners=[str(runner)],
        current_pids=[61000], current_supervisor_pid=61000, uid=501,
        processes=[(61001, 501, ["/bin/bash", str(runner)])])
    assert [row["pid"] for row in result["loops"]] == expected

def test_supervisor_replaced_after_child_check(monkeypatch, tmp_path):
    runner = tmp_path / "run-agentstack-mail.sh"
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: 61000)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "linux:150" if pid == 61001 else "linux:200")
    monkeypatch.setattr(checks, "_is_log_runner_supervisor", lambda *args: "linux:100")
    result = checks.legacy_mail_loops(tmp_path, current_runners=[str(runner)],
        current_pids=[61000], current_supervisor_pid=61000, uid=501,
        processes=[(61001, 501, ["/bin/bash", str(runner)])])
    assert [row["pid"] for row in result["loops"]] == [61001]

def test_direct_runner_parent_changes(monkeypatch, tmp_path):
    runner = tmp_path / "run-agentstack-mail.sh"
    parents = iter([61000, 62000])
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: next(parents))
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "linux:150")
    monkeypatch.setattr(checks, "_is_log_runner_supervisor", lambda *args: None)
    result = checks.legacy_mail_loops(tmp_path, current_runners=[str(runner)],
        current_pids=[61001], current_supervisor_pid=61000, current_birth="linux:150", uid=501,
        processes=[(61001, 501, ["/bin/bash", str(runner)])])
    assert [row["pid"] for row in result["loops"]] == [61001]
