"""The installed commit is recorded only when known, and reported as read at startup."""
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "scripts/install.sh").read_text()
sys.path.insert(0, str(ROOT / "dashboard"))
import server  # noqa: E402

RECORD = INSTALL[INSTALL.index('  plan "record the installed commit'):
                 INSTALL.index('  plan "install helper scripts into')]


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), "-c", "user.name=t",
                                    "-c", "user.email=t@example.invalid", *args], text=True).strip()


@pytest.mark.parametrize("state", ["clean", "modified", "untracked", "not-git"])
def test_only_a_clean_checkout_names_its_commit(tmp_path, state):
    repo, install = tmp_path / "repo", tmp_path / "install"
    repo.mkdir()
    install.mkdir()
    if state != "not-git":
        git(repo, "init", "-q")
        (repo / "file").write_text("one")
        git(repo, "add", "file")
        git(repo, "commit", "-q", "-m", "one")
    if state == "modified":
        (repo / "file").write_text("two")
    if state == "untracked":
        (repo / "extra").write_text("two")
    subprocess.run(["bash", "-c", f'set -euo pipefail\nplan() {{ :; }}\nrecord() {{\n{RECORD}\n}}\nDRY_RUN=false REPO_ROOT="$1" INSTALL_DIR="$2"\nrecord',
                    "_", str(repo), str(install)], check=True, env={"PATH": "/usr/bin:/bin", "GIT_CEILING_DIRECTORIES": str(tmp_path)})
    record = install / "REVISION"
    if state == "clean":
        assert record.read_text().strip() == git(repo, "rev-parse", "HEAD")
    else:
        assert not record.exists()


@pytest.mark.parametrize("content, expected", [("a" * 40 + "\n", "a" * 40), ("master", None), (None, None)])
def test_dashboard_reads_only_a_full_commit(tmp_path, monkeypatch, content, expected):
    monkeypatch.setattr(server, "HERE", str(tmp_path / "dashboard"))
    if content is not None:
        (tmp_path / "REVISION").write_text(content)
    assert server._installed_revision() == expected


def test_the_stale_record_is_removed_before_the_copy():
    body = INSTALL[INSTALL.index("install_payload() {"):]
    assert body.index('rm -f "$INSTALL_DIR/REVISION"') < body.index("copy_core_tree")
    assert body.index('> "$INSTALL_DIR/REVISION"') > body.index('cp "$REPO_ROOT/VERSION"')
