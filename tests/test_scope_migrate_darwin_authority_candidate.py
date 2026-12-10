from bin.lib import scope_migrate_checks as checks


def test_darwin_supervisor_refuses_lossy_ps_fallback(monkeypatch, tmp_path):
    runner = str(tmp_path / "run-agentstack-mail.sh")
    pid = 61000
    plausible = ["/usr/bin/python3", "/tmp/mail_log_runner.py", "/tmp/log", "/bin/bash", runner]
    monkeypatch.setattr(checks.sys, "platform", "darwin")
    monkeypatch.setattr(checks, "_read_proc_arguments", lambda pid: None)
    monkeypatch.setattr(checks, "_darwin_arguments", lambda pid: None)
    monkeypatch.setattr(checks, "_ps_processes", lambda: [(pid, 501, plausible)])
    monkeypatch.setattr(checks, "_process_uid", lambda pid: 501)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "darwin:Sun Dec  6 21:00:00 2026")
    assert checks._is_log_runner_supervisor(pid, runner, 501) is None


def test_darwin_supervisor_accepts_exact_argv(monkeypatch, tmp_path):
    runner = str(tmp_path / "run-agentstack-mail.sh")
    pid = 61000
    args = ["/usr/bin/python3", "/tmp/mail_log_runner.py", "/tmp/log with spaces", "/bin/bash", runner]
    monkeypatch.setattr(checks.sys, "platform", "darwin")
    monkeypatch.setattr(checks, "_read_proc_arguments", lambda pid: None)
    monkeypatch.setattr(checks, "_darwin_arguments", lambda pid: args)
    monkeypatch.setattr(checks, "_process_uid", lambda pid: 501)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "darwin:Sun Dec  6 21:00:00 2026")
    assert checks._is_log_runner_supervisor(pid, runner, 501) == "darwin:Sun Dec  6 21:00:00 2026"
