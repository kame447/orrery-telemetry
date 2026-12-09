from bin.lib import scope_migrate_checks as checks


def test_supervisor_identity_must_survive_inspection(monkeypatch, tmp_path):
    runner = str(tmp_path / 'run-agentstack-mail.sh')
    tokens = iter(['linux:100', 'linux:200'])
    monkeypatch.setattr(checks, '_process_birth_token', lambda pid: next(tokens))
    monkeypatch.setattr(checks, '_process_arguments', lambda pid: ['/usr/bin/python3', '/tmp/mail_log_runner.py', '/tmp/log', '/bin/bash', runner])
    monkeypatch.setattr(checks, '_process_uid', lambda pid: 501)
    assert checks._is_log_runner_supervisor(61000, runner, 501) is None


def test_supervisor_identity_stable(monkeypatch, tmp_path):
    runner = str(tmp_path / 'run-agentstack-mail.sh')
    monkeypatch.setattr(checks, '_process_birth_token', lambda pid: 'linux:100')
    monkeypatch.setattr(checks, '_process_arguments', lambda pid: ['/usr/bin/python3', '/tmp/mail_log_runner.py', '/tmp/log', '/bin/bash', runner])
    monkeypatch.setattr(checks, '_process_uid', lambda pid: 501)
    assert checks._is_log_runner_supervisor(61000, runner, 501) == 'linux:100'


def test_inferred_supervisor_uses_verified_birth(monkeypatch, tmp_path):
    runner = tmp_path / 'run-agentstack-mail.sh'
    runner.touch()
    monkeypatch.setattr(checks, '_process_ppid', lambda pid: 61000)
    monkeypatch.setattr(checks, '_is_log_runner_supervisor', lambda *args: 'linux:200')
    monkeypatch.setattr(checks, '_process_birth_token', lambda pid: 'linux:100' if pid == 61000 else 'linux:150')
    result = checks.legacy_mail_loops(tmp_path, current_runners=[str(runner)], current_pids=[61000], uid=501, processes=[(61001, 501, ['/bin/bash', str(runner)])])
    assert result['verified']
    assert [row['pid'] for row in result['loops']] == [61001]
