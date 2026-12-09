"""Isolated tests for cooperative resource admission; never use live state."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

pytest.importorskip("fcntl")
SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "agentstack-resource"
LOADER = importlib.machinery.SourceFileLoader("resource_governor", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
governor = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(governor)


def sample(limit=2):
    return {"cpus": 10, "load1": 1.0, "load5": 1.0, "memory": "normal",
            "limit": limit, "reason": "normal" if limit else "load-critical"}


@pytest.mark.parametrize("cpus,load1,load5,memory,expected", [
    (10, 3, 4, "normal", (2, "normal")),
    (4, 0, 0, "normal", (1, "normal")),
    (10, 8, 3, "normal", (1, "constrained")),
    (10, 3, 10, "normal", (1, "constrained")),
    (10, 15, 3, "normal", (0, "load-critical")),
    (10, 1, 1, "warning", (1, "constrained")),
    (10, 1, 1, "critical", (0, "memory-critical")),
    (10, 1, 1, "unknown", (0, "observation-unavailable")),
    (None, 1, 1, "normal", (0, "observation-unavailable")),
    (10, float("nan"), 1, "normal", (0, "observation-unavailable")),
])
def test_budget(cpus, load1, load5, memory, expected):
    assert governor.budget(cpus, load1, load5, memory) == expected


def test_slots_and_shrink(tmp_path, monkeypatch):
    monkeypatch.setattr(governor, "observe", lambda: sample())
    directory = governor.open_state(tmp_path / "state")
    leases = []
    try:
        for _ in range(2):
            lease, _ = governor.admission(directory, claim=True)
            assert lease is not None
            leases.append(lease)
        lease, status = governor.admission(directory, claim=True)
        assert lease is None and status["running"] == 2
        os.close(leases.pop(0))
        monkeypatch.setattr(governor, "observe", lambda: sample(1))
        lease, status = governor.admission(directory, claim=True)
        assert lease is None and status["running"] == 1
        os.close(leases.pop())
        lease, status = governor.admission(directory, claim=True)
        assert lease is not None
        leases.append(lease)
        _, status = governor.admission(directory, claim=False)
        assert status["running"] == 1
    finally:
        for fd in leases:
            os.close(fd)
        os.close(directory)


def test_denial_never_executes(tmp_path, monkeypatch):
    monkeypatch.setattr(governor, "observe", lambda: sample(0))
    marker = tmp_path / "started"
    rc = governor.main(["--state-dir", str(tmp_path / "state"), "run", "--wait-seconds", "0",
                        "--", sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"])
    assert rc == 75 and not marker.exists()


def test_exit_and_missing_command_release_slot(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(governor, "observe", lambda: sample())
    prefix = ["--state-dir", str(tmp_path / "state")]
    assert governor.main(prefix + ["run", "--", sys.executable, "-c", "raise SystemExit(19)"]) == 19
    assert governor.main(prefix + ["run", "--", str(tmp_path / "missing")]) == 127
    assert governor.main(prefix + ["status"]) == 0
    assert json.loads(capsys.readouterr().out)["running"] == 0


def test_reject_symlink_and_public_state(tmp_path, monkeypatch):
    monkeypatch.setattr(governor, "observe", lambda: sample())
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    public.chmod(0o755)
    assert governor.main(["--state-dir", str(public), "status"]) == 75
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    target = tmp_path / "target"
    target.write_text("unchanged")
    (state / "admission.lock").symlink_to(target)
    assert governor.main(["--state-dir", str(state), "status"]) == 75
    assert target.read_text() == "unchanged"


def test_cross_process_admission_and_release(tmp_path, monkeypatch):
    monkeypatch.setattr(governor, "observe", lambda: sample(1))
    state = tmp_path / "state"
    ready = tmp_path / "ready"
    finish = tmp_path / "finish"
    helper = (
        "import runpy,sys; "
        f"m=runpy.run_path({str(SCRIPT)!r}); "
        f"m['main'].__globals__['observe']=lambda:{sample(1)!r}; "
        "sys.exit(m['main'](sys.argv[1:]))"
    )
    child = (
        "import pathlib,time; "
        f"pathlib.Path({str(ready)!r}).touch(); "
        f"p=pathlib.Path({str(finish)!r}); "
        "exec('while not p.exists():\\n time.sleep(0.02)')"
    )
    prefix = ["--state-dir", str(state)]
    process = subprocess.Popen([sys.executable, "-c", helper, *prefix,
                                "run", "--wait-seconds", "0", "--", sys.executable, "-c", child])
    try:
        deadline = time.monotonic() + 8
        while not ready.exists() and time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.02)
        assert ready.exists()
        assert governor.main(prefix + ["run", "--wait-seconds", "0", "--", sys.executable, "-c", "pass"]) == 75
    finally:
        finish.touch()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=8)
    assert process.returncode == 0
    assert governor.main(prefix + ["run", "--wait-seconds", "0", "--", sys.executable, "-c", "pass"]) == 0
