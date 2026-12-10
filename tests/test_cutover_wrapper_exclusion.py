"""Real cross-process wrapper-lock regressions; services and CLI are isolated fixtures."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from bin.lib import cutover_wrapper as cw

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX service wrapper")
ROOT = Path(__file__).resolve().parents[1]


class Controller:
    def __init__(self, tag: str):
        self.tag = tag

    def list_services(self, home, plan):
        return [cw.ManagedService("dashboard", "systemd-user", "fixture.service")]

    def stop_service(self, home, service):
        (home / f"{self.tag}-stop").touch()
        if self.tag == "first":
            deadline = time.monotonic() + 10
            while not (home / "release").exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("test release not received")
                time.sleep(0.02)

    def start_service(self, home, service):
        (home / f"{self.tag}-start").touch()

    def wait_mail_ready(self, home, url):
        pass


def _call(home, operation, tag):
    backup = home / cw.BACKUPS_REL / "run-old"

    def cli(_path, args):
        if args[0] == "plan":
            plan = {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}
            return subprocess.CompletedProcess(args, 0, json.dumps(plan), "")
        if args[0] == "rollback":
            manifest = backup / "manifest.json"
            record = json.loads(manifest.read_text())
            manifest.write_text(json.dumps({**record, "phase": "rolled-back"}))
            return subprocess.CompletedProcess(args, 0, "CUTOVER_ROLLED_BACK", "")
        assert args[0] == "apply"
        return subprocess.CompletedProcess(args, 2, "", "PLAN_BLOCKED")

    controller = Controller(tag)
    if operation == "run":
        return cw.cmd_run(home, json_output=True, controller=controller, cli_runner=cli)
    return cw.cmd_rollback(home, backup, json_output=True, controller=controller, cli_runner=cli)


@pytest.fixture
def isolated_home(tmp_path):
    home = tmp_path / "home"
    backup = home / cw.BACKUPS_REL / "run-old"
    backup.mkdir(parents=True)
    (backup / "manifest.json").write_text(json.dumps({
        "schema_version": 1, "home": str(home), "phase": "committed",
    }))
    return home


@pytest.mark.parametrize("first", ["run", "rollback"])
@pytest.mark.parametrize("second", ["run", "rollback"])
def test_overlapping_operations_preserve_first_sentinel(isolated_home, first, second, capsys):
    home = isolated_home
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), str(home), first],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 8
        while not (home / "first-stop").exists():
            assert process.poll() is None, "first operation exited before stopping"
            assert time.monotonic() < deadline, "first operation did not reach stop barrier"
            time.sleep(0.02)
        sentinel = home / cw.SENTINEL_REL
        before = sentinel.read_bytes()
        assert _call(home, second, "second") == cw.EXIT_BLOCKED
        assert json.loads(capsys.readouterr().out)["reason"] == "CUTOVER_BUSY"
        assert sentinel.read_bytes() == before
        assert not (home / "second-stop").exists()
    finally:
        (home / "release").touch()
        try:
            output, errors = process.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
    assert process.returncode == (cw.EXIT_BLOCKED if first == "run" else cw.EXIT_READY), (output, errors)
    assert not (home / cw.SENTINEL_REL).exists()
    assert (home / cw.WRAPPER_LOCK_REL).is_file()


@pytest.mark.parametrize("operation", ["run", "rollback"])
@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "public", "writable-parent"])
def test_unsafe_lock_refuses_before_any_service_stop(isolated_home, operation, kind, capsys):
    home = isolated_home
    lock = home / cw.WRAPPER_LOCK_REL
    lock.parent.mkdir(mode=0o700)
    target = home / "unchanged"
    target.write_text("untouched")
    target.chmod(0o600)
    if kind == "symlink":
        lock.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, lock)
    elif kind == "fifo":
        os.mkfifo(lock, 0o600)
    elif kind == "public":
        lock.touch(mode=0o600)
        lock.chmod(0o644)
    else:
        lock.parent.chmod(0o777)
    try:
        assert _call(home, operation, "second") == cw.EXIT_BLOCKED
        assert json.loads(capsys.readouterr().out)["reason"] == "CUTOVER_LOCK_UNSAFE"
        assert not (home / "second-stop").exists()
        assert not (home / cw.SENTINEL_REL).exists()
        assert target.read_text() == "untouched"
    finally:
        lock.parent.chmod(0o700)


def test_existing_recovery_sentinel_is_not_replaced(isolated_home, capsys):
    home = isolated_home
    sentinel = home / cw.SENTINEL_REL
    sentinel.parent.mkdir(mode=0o700)
    before = b'{"active":true,"phase":"recovery_required"}'
    sentinel.write_bytes(before)
    assert _call(home, "run", "second") == cw.EXIT_BLOCKED
    assert json.loads(capsys.readouterr().out)["reason"] == "CUTOVER_MAINTENANCE_PRESENT"
    assert sentinel.read_bytes() == before
    assert not (home / "second-stop").exists()


@pytest.mark.parametrize("marker_kind", ["unbound", "different-backup", "malformed", "committed-restart",
                                         "publishing-mismatch", "publishing-invalid-phase", "publishing-symlink"])
def test_rollback_cannot_replace_unrelated_recovery(isolated_home, marker_kind, capsys):
    home = isolated_home
    marker = home / cw.SENTINEL_REL
    marker.parent.mkdir(mode=0o700)
    value = {"active": True, "phase": "recovery_required"}
    if marker_kind == "different-backup":
        value["backup"] = str(home / cw.BACKUPS_REL / "run-other")
    if marker_kind == "committed-restart":
        value["backup"] = str(home / cw.BACKUPS_REL / "run-old")
    manifest = home / cw.BACKUPS_REL / "run-old/manifest.json"
    if marker_kind.startswith("publishing-"):
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "phase": "publishing"}))
    if marker_kind == "publishing-mismatch":
        value["backup"] = str(home / cw.BACKUPS_REL / "run-other")
    if marker_kind == "publishing-invalid-phase":
        value["phase"] = ["recovery_required"]
    before = b"not-json" if marker_kind == "malformed" else json.dumps(value).encode()
    if marker_kind == "publishing-symlink":
        target = home / "marker-target"
        target.write_bytes(before)
        marker.symlink_to(target)
    else:
        marker.write_bytes(before)
    manifest_before = manifest.read_bytes()
    assert _call(home, "rollback", "second") == cw.EXIT_BLOCKED
    assert json.loads(capsys.readouterr().out)["reason"] == "CUTOVER_MAINTENANCE_PRESENT"
    assert marker.read_bytes() == before
    assert manifest.read_bytes() == manifest_before
    assert not (home / "second-stop").exists()


@pytest.mark.parametrize("bind_backup", [True, False])
def test_recovery_can_roll_back_unique_publishing_record(isolated_home, capsys, bind_backup):
    home = isolated_home
    backup = home / cw.BACKUPS_REL / "run-old"
    manifest = backup / "manifest.json"
    record = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({**record, "phase": "publishing"}))
    cw.write_sentinel(home, "recovery_required", backup=str(backup) if bind_backup else "")
    assert _call(home, "rollback", "second") == cw.EXIT_READY
    assert json.loads(capsys.readouterr().out)["status"] == "CUTOVER_ROLLED_BACK"
    assert json.loads(manifest.read_text())["phase"] == "rolled-back"
    assert not (home / cw.SENTINEL_REL).exists()


if __name__ == "__main__":
    sys.exit(_call(Path(sys.argv[1]), sys.argv[2], "first"))


@pytest.mark.parametrize("changed", [False, True])
def test_zero_exit_apply_blocked_is_not_restart_evidence(isolated_home, capsys, changed):
    home = isolated_home
    manifest = home / cw.BACKUPS_REL / "run-old/manifest.json"

    def cli(_path, args):
        if args[0] == "plan":
            plan = {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}
            return subprocess.CompletedProcess(args, 0, json.dumps(plan), "")
        assert args[0] == "apply"
        if changed:
            manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "phase": "rolled-back"}))
        return subprocess.CompletedProcess(args, 0, '{"status":"APPLY_BLOCKED"}', "")

    result = cw.cmd_run(home, json_output=True, controller=Controller("second"), cli_runner=cli)
    payload = json.loads(capsys.readouterr().out)
    assert result == cw.EXIT_UNKNOWN
    assert payload["status"] == "CUTOVER_RECOVERY_REQUIRED"
    assert payload["recovery_steps"] == []
    assert payload["rollback_command"] == ""
    assert not (home / "second-start").exists()
    assert json.loads((home / cw.SENTINEL_REL).read_text())["phase"] == "recovery_required"


@pytest.mark.parametrize("existing_backup", [False, True])
@pytest.mark.parametrize("rc,out,err", [
    (3, "", "CUTOVER_UNVERIFIED (OSError)"),
    (130, "", "CUTOVER_INTERRUPTED"),
    (-9, "", ""),
    (2, "", "unexpected failure"),
    (2, '{"status":"APPLY_BLOCKED"}', ""),
    (0, "", ""),
    (3, "", "PLAN_BLOCKED (ACTIVE_WRITER)"),
    (2, "unexpected stdout", "PLAN_BLOCKED (ACTIVE_WRITER)"),
])
def test_unknown_apply_does_not_authorize_restart(isolated_home, capsys, existing_backup, rc, out, err):
    home = isolated_home
    if not existing_backup:
        import shutil
        shutil.rmtree(home / cw.BACKUPS_REL)

    def cli(_path, args):
        if args[0] == "plan":
            plan = {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}
            return subprocess.CompletedProcess(args, 0, json.dumps(plan), "")
        assert args[0] == "apply"
        return subprocess.CompletedProcess(args, rc, out, err)

    result = cw.cmd_run(home, json_output=True, controller=Controller("second"), cli_runner=cli)
    payload = json.loads(capsys.readouterr().out)
    assert result == cw.EXIT_UNKNOWN
    assert payload["status"] == "CUTOVER_RECOVERY_REQUIRED"
    assert payload["recovery_steps"] == []
    assert payload["rollback_command"] == ""
    assert not (home / "second-start").exists()
    assert json.loads((home / cw.SENTINEL_REL).read_text())["phase"] == "recovery_required"


@pytest.mark.parametrize("existing_backup", [False, True])
def test_explicit_plan_refusal_still_allows_restart(isolated_home, capsys, existing_backup):
    home = isolated_home
    if not existing_backup:
        import shutil
        shutil.rmtree(home / cw.BACKUPS_REL)
    assert _call(home, "run", "second") == cw.EXIT_BLOCKED
    payload = json.loads(capsys.readouterr().out)
    assert payload["reason"] == "CUTOVER_APPLY_BLOCKED"
    assert (home / "second-start").exists()
    assert not (home / cw.SENTINEL_REL).exists()


@pytest.mark.parametrize("existing_backup", [False, True])
def test_failed_stop_and_restore_does_not_infer_missing_backup_evidence(isolated_home, capsys, existing_backup):
    home = isolated_home
    if not existing_backup:
        import shutil
        shutil.rmtree(home / cw.BACKUPS_REL)

    class FailingController(Controller):
        def stop_service(self, home, service):
            raise cw.ServiceControlError("stop failed")

        def start_service(self, home, service):
            raise cw.ServiceControlError("restore failed")

    def cli(_path, args):
        assert args[0] == "plan"  # No apply was attempted.
        plan = {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}
        return subprocess.CompletedProcess(args, 0, json.dumps(plan), "")

    assert cw.cmd_run(home, json_output=True, controller=FailingController("second"), cli_runner=cli) == cw.EXIT_UNKNOWN
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "STOP_RESTORE_FAILED"
    assert bool(payload["recovery_steps"]) is not existing_backup
    assert payload["rollback_command"] == ""
    assert json.loads((home / cw.SENTINEL_REL).read_text())["phase"] == "recovery_required"


@pytest.mark.parametrize("rc,plan", [
    (2, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}),
    (3, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}),
    (130, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}),
    (-9, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}),
    (3, {"cutover": {"result": "not-needed", "reason": "ALREADY_INSTANCE", "exit_code": 0}}),
    (0, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": False}, "writers": []}),
    (0, {"cutover": {"result": "ready", "reason": "fixture", "exit_code": "0"}, "writers": []}),
    (0, {"cutover": {"result": "ready", "reason": "fixture"}, "writers": []}),
    (0, {"cutover": {"result": "blocked", "reason": "PLAN_BLOCKED", "exit_code": 0}}),
    (0, {"cutover": ["ready"]}),
    (0, ["ready"]),
    (0, None),
])
def test_invalid_preflight_never_stops_services(isolated_home, capsys, rc, plan):
    home = isolated_home
    calls = []

    def cli(_path, args):
        calls.append(args[0])
        if args[0] == "plan":
            return subprocess.CompletedProcess(args, rc, json.dumps(plan), "")
        return subprocess.CompletedProcess(args, 2, "", "PLAN_BLOCKED")

    assert cw.cmd_run(home, json_output=True, controller=Controller("invalid"),
                      cli_runner=cli) == cw.EXIT_UNKNOWN
    assert calls == ["plan"]
    assert json.loads(capsys.readouterr().out)["status"] == "UNKNOWN"
    assert not (home / "invalid-stop").exists()
    assert not (home / cw.SENTINEL_REL).exists()
    assert not (home / cw.WRAPPER_LOCK_REL).exists()


def test_preflight_uses_cutover_code_not_top_level(isolated_home):
    plan = {"result": "ready", "exit_code": 0,
            "cutover": {"result": "blocked", "reason": "MAIL_AUTO_REQUIRED", "exit_code": 2}}
    code, observed = cw._run_preflight(isolated_home, lambda _, args:
        subprocess.CompletedProcess(args, 2, json.dumps(plan), ""))
    assert code == cw.EXIT_BLOCKED
    assert observed == plan

@pytest.mark.parametrize("phase,rc,out,err", [
    ("committed", 0, "CUTOVER_COMPLETE ({backup})", "CUTOVER_UNVERIFIED (OSError)"),
    ("committed", 0, "CUTOVER_COMPLETE_extra ({backup})", ""),
    ("committed", 0, '{"status":"CUTOVER_COMPLETE","backup":"{backup}"}', ""),
    ("rolled-back", 3, "", "CUTOVER_ROLLED_BACK: CUTOVER_VERIFICATION_FAILED ({backup})"),
    ("rolled-back", -9, "", "CUTOVER_ROLLED_BACK: CUTOVER_VERIFICATION_FAILED ({backup})"),
    ("rolled-back", 2, "unexpected stdout", "CUTOVER_ROLLED_BACK: CUTOVER_VERIFICATION_FAILED ({backup})"),
    ("rolled-back", 2, "", "CUTOVER_ROLLED_BACK_extra ({backup})"),
    ("rolled-back", 2, '{"status":"CUTOVER_ROLLED_BACK","backup":"{backup}"}', ""),
])
def test_terminal_output_must_match_cli_contract(isolated_home, capsys, phase, rc, out, err):
    home = isolated_home
    backup = home / cw.BACKUPS_REL / "run-new"

    def cli(_path, args):
        if args[0] == "plan":
            plan = {"cutover": {"result": "ready", "reason": "fixture", "exit_code": 0}, "writers": []}
            return subprocess.CompletedProcess(args, 0, json.dumps(plan), "")
        assert args[0] == "apply"
        backup.mkdir()
        (backup / "manifest.json").write_text(json.dumps({
            "schema_version": 1, "home": str(home), "phase": phase,
        }))
        return subprocess.CompletedProcess(args, rc, out.replace("{backup}", str(backup)),
                                           err.replace("{backup}", str(backup)))

    assert cw.cmd_run(home, json_output=True, controller=Controller("terminal"),
                      cli_runner=cli) == cw.EXIT_UNKNOWN
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "CUTOVER_RECOVERY_REQUIRED"
    assert payload["rollback_command"] == ""
    assert payload["recovery_steps"] == []
    assert not (home / "terminal-start").exists()
    assert json.loads((home / cw.SENTINEL_REL).read_text())["phase"] == "recovery_required"
