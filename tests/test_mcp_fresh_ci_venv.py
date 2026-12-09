"""Guard the macOS CI interpreter boundary used by fresh import/process tests."""
import os
from pathlib import Path
import subprocess

import pytest


def test_macos_ci_uses_venv_for_import_and_real_process_e2e():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    macos_job = workflow.split("\n  tests:\n", 1)[1]
    assert "runs-on: macos-26\n" in macos_job
    assert 'HOMEBREW_NO_AUTO_UPDATE: "1"' in macos_job
    assert 'HOMEBREW_NO_INSTALL_UPGRADE: "1"' in macos_job
    assert 'python3 -m venv "$RUNNER_TEMP/orrery-ci-venv"' in macos_job
    assert '"$RUNNER_TEMP/orrery-ci-venv/bin/python3" -m pip install ' in macos_job
    assert 'echo "$RUNNER_TEMP/orrery-ci-venv/bin" >> "$GITHUB_PATH"' in macos_job
    assert 'sys.prefix != sys.base_prefix' in macos_job
    assert 'is_relative_to(site)' in macos_job
    assert '"$RUNNER_TEMP/orrery-ci-venv/bin/python3" -m pip install --only-binary=:all: uv' in macos_job
    assert 'Path(uv).resolve().is_relative_to(Path(sys.prefix).resolve())' in macos_job
    assert 'brew install tmux uv' not in macos_job
    assert 'PYTHONPATH=.:packages/agentstack_mail/src python3 -m pytest' in macos_job


@pytest.mark.skipif(
    os.name != "posix" or not Path("/bin/bash").is_file() or not Path("/bin/cp").is_file(),
    reason="native-tool setup fixture requires POSIX /bin/bash and /bin/cp",
)
@pytest.mark.parametrize("tool,step_name,version_flag", [
    ("tmux", "Install tmux", "-V"),
    ("fswatch", "Install fswatch for FSEvents", "--version"),
])
@pytest.mark.parametrize("state", ["installed", "missing", "install-fails"])
def test_native_tool_setup_is_required_without_reinstalling_working_binaries(
        tmp_path, tool, step_name, version_flag, state):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    macos = workflow.split("\n  tests:\n", 1)[1].split("\n  test-plan:\n", 1)[0]
    step = macos.split("      - name: " + step_name + "\n", 1)[1].split("      - ", 1)[0]
    assert "timeout-minutes: 10" in step
    script = "\n".join(line[10:] for line in step.split("        run: |\n", 1)[1].splitlines())
    native_bin = tmp_path / "bin"
    native_bin.mkdir()
    calls = tmp_path / "calls.txt"
    template = tmp_path / "native-tool"
    template.write_text('#!/bin/bash\nprintf "native:%s\\n" "$*" >> "$TOOL_CALLS"\nprintf "fixture 1.0\\n"\n')
    template.chmod(0o755)
    if state == "installed":
        (native_bin / tool).write_bytes(template.read_bytes())
        (native_bin / tool).chmod(0o755)
    brew = native_bin / "brew"
    brew.write_text('#!/bin/bash\nprintf "brew:%s\\n" "$*" >> "$TOOL_CALLS"\n'
                    '[ "$TOOL_STATE" != install-fails ] || exit 27\n'
                    '/bin/cp "$TOOL_TEMPLATE" "$TOOL_BIN/$TOOL_NAME"\n')
    brew.chmod(0o755)
    result = subprocess.run(["/bin/bash", "-c", script], text=True, capture_output=True, timeout=5,
        env=dict(os.environ, PATH=str(native_bin), TOOL_CALLS=str(calls), TOOL_NAME=tool,
                 TOOL_BIN=str(native_bin), TOOL_TEMPLATE=str(template), TOOL_STATE=state))
    expected = [] if state == "installed" else ["brew:install " + tool]
    if state == "install-fails":
        assert result.returncode == 27
    else:
        assert result.returncode == 0, result.stderr
        expected.append("native:" + version_flag)
    assert calls.read_text().splitlines() == expected
