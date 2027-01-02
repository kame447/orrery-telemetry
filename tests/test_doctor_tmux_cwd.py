"""Read-only diagnostics for stale tmux working directories (issue #25)."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

DOCTOR = Path(__file__).resolve().parents[1] / "scripts" / "doctor.sh"


def run_diagnostic(wrapper, cwd, env):
    source = DOCTOR.read_text()
    start = source.index("\nreport_tmux_stale_cwd() {") + 1
    end = source.index("\n}\n", start) + 3
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c",
         wrapper + "\n" + source[start:end] + "\nreport_tmux_stale_cwd"],
        cwd=cwd, env={**env, "PYTHON_BIN": sys.executable}, text=True,
        capture_output=True, check=True, timeout=15,
    )


def with_probes(tmp_path, **probes):
    bin_dir = tmp_path / "probe-bin"
    bin_dir.mkdir()
    for name, script in probes.items():
        executable = bin_dir / name
        executable.write_text("#!/bin/bash\n" + script)
        executable.chmod(0o755)
    return {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}


def test_diagnostic_reports_missing_paths_not_healthy_paths(tmp_path):
    healthy = tmp_path / "healthy workspace"
    missing = tmp_path / "removed workspace"
    healthy.mkdir()
    device = hex(healthy.stat().st_dev)
    inode = healthy.stat().st_ino
    wrapper = """
tmux() {
  case "$1" in
    list-panes) printf '%s\\n' '%0 900000001' '%1 900000002' '%2 900000003';;
    display-message) return 1;;
    *) return 99;;
  esac
}
"""
    env = with_probes(
        tmp_path,
        ps="""
case "$2" in
  900000001) echo 900000011;;
  900000002) echo 900000012;;
  *) exit 1;;
esac
""",
        lsof=f"""
case "$3" in
  900000011) cwd={shlex.quote(str(missing))};;
  900000012) cwd={shlex.quote(str(healthy))};;
  *) exit 1;;
esac
printf 'p%s\\nfcwd\\nD{device}\\ni{inode}\\nn%s\\n' "$3" "$cwd"
""",
    )
    result = run_diagnostic(wrapper, tmp_path, env)
    assert "tmux pane %0 working directory unavailable" in result.stderr
    assert "removed" in result.stderr
    assert "%1" not in result.stderr
    assert "%2" not in result.stderr
    assert healthy.is_dir()


@pytest.fixture
def darwin_tmux():
    if sys.platform != "darwin":
        pytest.skip("macOS tmux cwd reproduction")
    real = shutil.which("tmux")
    if not real:
        pytest.skip("real tmux required")
    with tempfile.TemporaryDirectory(prefix="orr-cwd-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        healthy = root / "healthy workspace"
        healthy.mkdir()
        command = [real, "-S", str(root / "sock"), "-f", os.devnull]
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env["SHELL"] = "/bin/bash"

        def tmux(*args, cwd=healthy):
            return subprocess.run(
                [*command, *args], cwd=cwd, env=env, text=True,
                capture_output=True, check=True, timeout=10,
            ).stdout

        wrapper = "tmux() { " + shlex.join(command) + ' "$@"; }'
        try:
            yield root, healthy, tmux, wrapper, env
        finally:
            subprocess.run([*command, "kill-server"], cwd=healthy, env=env,
                           capture_output=True, timeout=10)


def test_real_deleted_cwd_is_reported_and_explicit_cd_recovers(darwin_tmux):
    root, healthy, tmux, wrapper, env = darwin_tmux
    stale = root / "removed workspace"
    stale.mkdir()
    tmux("new-session", "-d", "-s", "seed", "-c", str(stale), "sleep 60", cwd=stale)
    assert "working directory unavailable" not in run_diagnostic(wrapper, healthy, env).stderr
    stale.rmdir()
    before = tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_current_path}")
    result = run_diagnostic(wrapper, healthy, env)
    assert "tmux pane" in result.stderr
    assert "removed" in result.stderr
    assert tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_current_path}") == before
    # Existing top-level launchers explicitly cd inside the pane.
    tmux("new-session", "-d", "-s", "recovery", "-c", str(healthy),
         "cd " + shlex.quote(str(healthy)) + " && exec sleep 60")
    # Detached new-session may return before the shell executes its explicit cd.
    deadline = time.monotonic() + 3
    while True:
        actual = tmux("display-message", "-p", "-t", "recovery:0.0",
                      "#{pane_current_path}").strip()
        if actual == str(healthy) or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    assert actual == str(healthy)


def test_real_recreated_cwd_is_still_reported(darwin_tmux):
    root, healthy, tmux, wrapper, env = darwin_tmux
    stale = root / "recreated workspace"
    stale.mkdir()
    old_inode = stale.stat().st_ino
    tmux("new-session", "-d", "-s", "seed", "-c", str(stale), "sleep 60", cwd=stale)
    assert "working directory unavailable" not in run_diagnostic(wrapper, healthy, env).stderr

    stale.rmdir()
    stale.mkdir()
    assert stale.stat().st_ino != old_inode
    result = run_diagnostic(wrapper, healthy, env)
    assert "tmux pane %0 working directory unavailable" in result.stderr
    assert "tmux server working directory unavailable" in result.stderr


@pytest.mark.parametrize(("directory", "locale"), [
    ("資料", "C"),
    (r"with\backslash", "en_US.UTF-8"),
], ids=["japanese-in-c-locale", "backslash-in-utf8-locale"])
def test_real_healthy_cwd_survives_display_path_escaping(darwin_tmux, directory, locale):
    root, healthy, tmux, wrapper, env = darwin_tmux
    workspace = root / directory
    workspace.mkdir()
    env["LC_ALL"] = locale
    tmux("new-session", "-d", "-s", "seed", "-c", str(workspace), "sleep 60", cwd=workspace)
    assert "working directory unavailable" not in run_diagnostic(wrapper, healthy, env).stderr
    workspace.rmdir()
    workspace.mkdir()
    result = run_diagnostic(wrapper, healthy, env)
    assert "tmux pane %0 working directory unavailable" in result.stderr
    assert "tmux server working directory unavailable" in result.stderr


@pytest.mark.parametrize("probe_ok", [True, False])
def test_diagnostic_server_cwd_requires_successful_observation(tmp_path, probe_ok):
    missing = tmp_path / "removed server workspace"
    wrapper = """
tmux() {
  case "$1" in
    list-panes) return 0;;
    display-message) printf '900000004\\n';;
    *) return 99;;
  esac
}
"""
    env = with_probes(tmp_path, lsof=f"""
printf 'p900000004\\nfcwd\\nD0x1\\ni42\\nn%s\\n' {shlex.quote(str(missing))}
exit {0 if probe_ok else 1}
""")
    result = run_diagnostic(wrapper, tmp_path, env)
    assert ("tmux server working directory unavailable" in result.stderr) == probe_ok
