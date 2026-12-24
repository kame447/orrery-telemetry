import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest
from dashboard import server

@pytest.mark.parametrize("stage", ["before_rename", "after_release", "unchanged"])
def test_resume_old_shell_is_not_destroyed_when_replaced(tmp_path, monkeypatch, stage):
    binary = shutil.which("tmux")
    if not binary:
        pytest.skip("tmux is not installed")
    # Explicitly isolate both normal 'tmux' CLI and the server's transport.
    socket_dir = Path(tempfile.mkdtemp(prefix="resume-race-"))
    monkeypatch.setenv("TMUX_TMPDIR", str(socket_dir))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    socket = socket_dir / ("tmux-" + str(os.getuid())) / "default"
    socket.parent.mkdir(mode=0o700, exist_ok=True)
    name = "FixtureOld"
    def t(*args, check=True):
        return subprocess.run([binary, "-f", "/dev/null", "-S", str(socket), *args], text=True, capture_output=True, check=check, timeout=5)
    def identity(target):
        return t("display-message", "-p", "-t", target, "#{session_id}|#{session_created}|#{pid}|#{pane_id}|#{pane_pid}").stdout.strip()
    # Use a live shell with no children, not a real provider or user's shell.
    shell = "/bin/bash"
    changed = []
    marker = tmp_path / "started"
    def replace(old):
        t("respawn-pane", "-k", "-t", old, shell, "--noprofile", "--norc")
        changed.append(identity(old))
    try:
        old = t("new-session", "-d", "-P", "-F", "#{session_id}", "-s", name, shell, "--noprofile", "--norc").stdout.strip()
        before = identity(old)
        proof = "|".join(before.split("|")[:3])
        monkeypatch.setattr(server, "lookup_agent", lambda *a, **kw: {"category":"finished","running":False})
        # Exercise real _permission_stopped_terminal and the staged launcher.
        # The private transport is deliberately fixed to our disposable socket.
        def run(args, **kwargs):
            result = t(*args, check=False)
            if stage == "after_release" and args[:2] == ["wait-for", "-S"] and result.returncode == 0:
                replace(old)
            return result
        monkeypatch.setattr(server, "_tmux_run", run)
        def open_window(*args, **kwargs):
            if stage == "before_rename":
                replace(old)
            return {"ok":True,"adapter":"fixture"}
        monkeypatch.setattr(server, "_open_terminal_tmux", open_window)
        # Confirm that the original is a recognized stopped shell.
        assert server._permission_stopped_terminal(name, server.tmux_state()) == proof
        command = "printf started > " + str(marker) + "; /bin/sleep 30"
        reply = server._launch_claude_resume_tmux(
            ["tmux","new-session","-A","-s",name,"-c",str(tmp_path),"/bin/bash","-c",command],
            title=name, open_terminal=True, replace_husk=True, expected_husk=proof)
        names = t("list-sessions", "-F", "#{session_id}:#{session_name}").stdout.splitlines()
        print("stage", stage, "before", before, "changed", changed, "result", reply, "sessions", names)
        retained = next(row.split(":", 1)[1] for row in names if row.startswith(old + ":"))
        if stage == "before_rename":
            assert not reply["ok"] and retained == name, (reply, names)
        else:
            retained = retained.replace("_husk-", ".husk-")  # tmux 3.4 writes "." in a name as "_".
            assert reply["ok"] and retained.startswith(name + ".husk-"), (reply, names)
            assert reply["warning"] == "Original shell retained in " + retained
        if stage != "unchanged":
            assert changed and changed[0].split("|")[:4] == before.split("|")[:4]
            assert changed[0].split("|")[-1] != before.split("|")[-1]
    finally:
        t("kill-server", check=False)
        shutil.rmtree(socket_dir, ignore_errors=True)
