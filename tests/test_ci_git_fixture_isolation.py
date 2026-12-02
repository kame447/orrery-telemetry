"""Git fixtures must stay isolated even when pytest is started by Git."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("node", [
    "tests/test_ci_test_scope.py::test_real_git_change_records_preserve_full_fallback",
    "tests/test_changelog_release.py::test_released_checkout_keeps_fragment_directory_and_links",
])
def test_git_fixture_does_not_change_the_callers_repository(tmp_path, node):
    parent = tmp_path / "caller"
    parent.mkdir()
    clean_env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}

    def git(*args):
        return subprocess.check_output(["git", "-C", str(parent), *args], env=clean_env)

    git("-c", "init.templateDir=", "init", "-q")
    tracked = parent / "tracked"
    tracked.write_text("original\n")
    git("add", "tracked")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "-qm", "caller baseline")
    tracked.write_text("uncommitted caller work\n")
    refs = git("show-ref")
    staged = git("diff", "--cached", "--raw")

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--noconftest", "-q", "--basetemp", str(tmp_path / "child"), node],
        cwd=ROOT, env={**clean_env, "GIT_DIR": str(parent / ".git"), "GIT_WORK_TREE": str(parent),
                       "GIT_INDEX_FILE": str(parent / ".git/index")},
        text=True, capture_output=True, timeout=60,
    )

    assert git("show-ref") == refs, "fixture changed the caller's Git refs"
    assert git("diff", "--cached", "--raw") == staged, "fixture changed the caller's Git index"
    assert tracked.read_text() == "uncommitted caller work\n"
    assert result.returncode == 0, result.stdout + result.stderr
