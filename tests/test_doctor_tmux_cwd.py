"""Read-only diagnostics for stale tmux working directories (issue #25)."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

import pytest

DOCTOR = Path(__file__).resolve().parents[1] / "scripts" / "doctor.sh"


def run_diagnostic(wrapper, cwd, env):
    source = DOCTOR.read_text()
    start = source.index("\nreport_tmux_stale_cwd() {") + 1
    end = source.index("\n}\n", start) + 3
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c",
         wrapper + "\n" + source[start:end] + "\nreport_tmux_stale_cwd"],
        cwd=cwd, env=env, text=True, capture_output=True, check=True, timeout=15,
    )


def test_diagnostic_reports_missing_paths_not_healthy_paths(tmp_path):
    healthy = tmp_path / "healthy workspace"
    missing = tmp_path / "removed workspace"
    healthy.mkdir()
    wrapper = f"""
tmux() {{
  case "$1" in
    list-panes) printf '%s\\n' '%0' '%1' '%2';;
    display-message)
      [[ $# -eq 5 ]] || return 1
      case "$4" in
        %0) printf '%s\\n' {shlex.quote(str(missing))};;
        %1) printf '%s\\n' {shlex.quote(str(healthy))};;
        %2) return 1;;
        *) return 1;;
      esac;;
    *) return 99;;
  esac
}}
"""
    result = run_diagnostic(wrapper, tmp_path, os.environ.copy())
    assert "tmux pane %0 working directory unavailable" in result.stderr
    assert "removed" in result.stderr
    assert "%1" not in result.stderr
    assert "%2" not in result.stderr
    assert healthy.is_dir()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS deleted-cwd tmux reproduction")
def test_real_deleted_cwd_is_reported_and_explicit_cd_recovers():
    real = shutil.which("tmux")
    if not real:
        pytest.skip("real tmux required")
    with tempfile.TemporaryDirectory(prefix="orr-cwd-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        stale = root / "removed workspace"
        healthy = root / "healthy workspace"
        stale.mkdir()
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
            assert tmux("display-message", "-p", "-t", "recovery:0.0",
                        "#{pane_current_path}").strip() == str(healthy)
        finally:
            subprocess.run([*command, "kill-server"], cwd=healthy, env=env,
                           capture_output=True, timeout=10)


@pytest.mark.parametrize("probe_ok", [True, False])
def test_diagnostic_server_cwd_requires_successful_observation(tmp_path, probe_ok):
    missing = tmp_path / "removed server workspace"
    wrapper = f"""
tmux() {{
  case "$1" in
    list-panes) return 0;;
    display-message) printf '12345\\n';;
    *) return 99;;
  esac
}}
lsof() {{
  printf 'p12345\\nfcwd\\nn%s\\n' {shlex.quote(str(missing))}
  return {0 if probe_ok else 1}
}}
"""
    result = run_diagnostic(wrapper, tmp_path, os.environ.copy())
    assert ("tmux server working directory unavailable" in result.stderr) == probe_ok
