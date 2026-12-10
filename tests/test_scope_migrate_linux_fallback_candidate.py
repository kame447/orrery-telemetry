from types import SimpleNamespace
import pytest
from bin.lib import scope_migrate_checks as checks

@pytest.fixture
def linux_without_proc(monkeypatch):
    monkeypatch.setattr(checks.sys, "platform", "linux")
    monkeypatch.setattr(checks, "_read_proc_processes", lambda: None)
    monkeypatch.setattr(checks, "_read_proc_arguments", lambda pid: None)
    monkeypatch.setattr(checks, "_ps_processes", lambda: [(61001, 123, ["bash", "/tmp/run-agentstack-mail.sh"])])
    monkeypatch.setattr(checks, "_ps_command", lambda: "/bin/ps")
    monkeypatch.setattr(checks.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="Sun Dec  6 05:00:00 2026" if "lstart=" in a[0] else "123"))
    def missing(*args, **kwargs):
        raise FileNotFoundError
    monkeypatch.setattr(checks.Path, "read_text", missing)

def test_linux_table_unavailable(linux_without_proc):
    assert checks._process_table() is None

def test_linux_argv_unavailable(linux_without_proc):
    assert checks._process_arguments(61001) is None

def test_linux_birth_unavailable(linux_without_proc):
    assert checks._process_birth_token(61001) is None

def test_linux_parent_unavailable(linux_without_proc):
    assert checks._process_ppid(61001) is None

def test_linux_table_listing_denied(monkeypatch):
    monkeypatch.setattr(checks.Path, "is_dir", lambda self: True)
    def denied(self):
        raise PermissionError
    monkeypatch.setattr(checks.Path, "iterdir", denied)
    assert checks._read_proc_processes() is None
