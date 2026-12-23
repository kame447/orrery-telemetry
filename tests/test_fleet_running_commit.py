"""The installed commit is recorded only when known, and reported as read at startup."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "scripts/install.sh").read_text()
sys.path.insert(0, str(ROOT / "dashboard"))
import server  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
import test_gemini_core_install_boundary as payload  # noqa: E402
from service_teardown import TEST_LABEL_PREFIX  # noqa: E402

FUNCTIONS = INSTALL[INSTALL.index("# HEAD of this checkout, or nothing"):INSTALL.index("install_payload() {")]
MAIN = INSTALL[INSTALL.index("\nmain() {"):INSTALL.index('\nmain "$@"')]


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), "-c", "user.name=t",
                                    "-c", "user.email=t@example.invalid", *args], text=True).strip()


@pytest.mark.parametrize("state", ["clean", "modified", "untracked", "hidden-untracked",
                                   "moved-during-copy", "edited-during-copy", "not-git"])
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
    if state in ("untracked", "hidden-untracked"):
        (repo / "extra").write_text("two")
    if state == "hidden-untracked":
        git(repo, "config", "status.showUntrackedFiles", "no")
    during = {"moved-during-copy": "echo two > \"$REPO_ROOT/file\"; git -C \"$REPO_ROOT\" "
                                   "-c user.name=t -c user.email=t@example.invalid commit -qam two",
              "edited-during-copy": "echo two > \"$REPO_ROOT/file\""}.get(state, ":")
    # The order main() uses: note the commit, copy (here: `during`), record.
    script = (f'set -euo pipefail\nplan() {{ :; }}\n{FUNCTIONS}\n'
              'DRY_RUN=false REPO_ROOT="$1" INSTALL_DIR="$2"\n'
              'rm -f "$INSTALL_DIR/REVISION"\nbefore="$(clean_checkout_revision)"\n'
              f'{during}\nrecord_installed_revision "$before"')
    (install / "REVISION").write_text("d" * 40 + "\n")
    subprocess.run(["bash", "-c", script, "_", str(repo), str(install)], check=True,
                   env={"PATH": "/usr/bin:/bin", "GIT_CEILING_DIRECTORIES": str(tmp_path)})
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


def test_the_commit_is_noted_before_copying_and_recorded_before_the_dashboard_starts():
    order = ['source_revision="$(clean_checkout_revision)"', "\n  install_payload\n",
             "\n  install_gemini_provider\n", 'record_installed_revision "$source_revision"',
             'start_service "$service_kind"']
    assert sorted(order, key=MAIN.index) == order


SERVE = """
import threading, urllib.request
from http.server import ThreadingHTTPServer
from dashboard import server
with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
    threading.Thread(target=httpd.handle_request, daemon=True).start()
    with urllib.request.urlopen("http://127.0.0.1:%s/api/version" % httpd.server_port, timeout=10) as reply:
        print(reply.read().decode())
"""


def test_a_normal_install_is_reported_by_the_dashboard_it_starts(tmp_path, monkeypatch):
    """The real payload copy and record, then the installed server over HTTP."""
    source = tmp_path / "source"
    git(tmp_path, "clone", "-q", "--local", str(ROOT), str(source))
    head = git(source, "rev-parse", "HEAD")
    install = tmp_path / "installed"
    install.mkdir()
    monkeypatch.setattr(payload, "ROOT", source)
    monkeypatch.setattr(payload, "INSTALLER", source / "scripts/install.sh")
    result = payload._run_install_payload(install, tier="tier0")
    assert result.returncode == 0, result.stderr
    subprocess.run(["bash", "-c", f'set -euo pipefail\nplan() {{ :; }}\n{FUNCTIONS}\n'
                    'DRY_RUN=false REPO_ROOT="$1" INSTALL_DIR="$2"\n'
                    'record_installed_revision "$3"', "_", str(source), str(install), head], check=True)
    served = subprocess.run([sys.executable, "-B", "-c", SERVE], cwd=install, capture_output=True,
                            text=True, timeout=60, env={**os.environ, "AGENTSTACK_HOME": str(install),
                                                        "AGENTSTACK_HOOKS_DIR": str(install / "hooks"),
                                                        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX})
    assert served.returncode == 0, served.stderr
    assert json.loads(served.stdout.strip().splitlines()[-1])["commit"] == head
