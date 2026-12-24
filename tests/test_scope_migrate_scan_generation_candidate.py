import os
from pathlib import Path

import pytest

from bin.lib import scope_migrate_checks as checks


def stat_text(tick, state="S"):
    fields = [state, "1"] + ["0"] * 17 + [str(tick)]
    return "61001 (name with spaces) " + " ".join(fields) + "\n"


@pytest.mark.parametrize("argv,state", [
    (b"/bin/sleep\0" b"1\0", "S"),
    (b"", "Z"),
])
def test_scan_rejects_generation_change(monkeypatch, tmp_path, argv, state):
    proc = tmp_path / "proc"
    entry = proc / "61001"
    entry.mkdir(parents=True)
    uid = os.getuid()
    (entry / "status").write_text("Uid:\t" + "\t".join([str(uid)] * 4) + "\n")
    (entry / "stat").write_text(stat_text(10))
    def fixture_path(*parts):
        path = Path(*parts)
        return proc / path.relative_to("/proc") if path.is_relative_to("/proc") else path
    monkeypatch.setattr(checks, "Path", fixture_path)
    ticks = iter(range(11, 20))  # another process takes the PID during every read
    def argv_read(pid):
        (entry / "stat").write_text(stat_text(next(ticks), state))
        return ["/bin/sleep", "1"] if argv else None
    monkeypatch.setattr(checks, "_read_proc_arguments", argv_read)
    rows = checks._read_proc_processes()
    assert rows == [(61001, None, None)]
    assert not checks.legacy_mail_loops(tmp_path, processes=rows)["verified"]
    monkeypatch.setattr(checks, "_process_table", lambda: rows)
    assert checks.inspect_dashboard_runtime(tmp_path)["process_unverified"]
