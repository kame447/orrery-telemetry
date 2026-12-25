"""The commit an install records is the one that the dashboard it starts reports."""
import json
import os
from pathlib import Path
import subprocess
import sys

import _installed_client_payload as payload
from service_teardown import TEST_LABEL_PREFIX

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = "\n".join(payload._function(payload._installer_text(), name)
                      for name in ("checkout_commit", "record_installed_commit"))


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), "-c", "user.name=t",
                                    "-c", "user.email=t@example.invalid", *args], text=True).strip()


def record(source, install, commit):
    subprocess.run(["bash", "-c", f'set -euo pipefail\nplan() {{ :; }}\n{FUNCTIONS}\n'
                    'DRY_RUN=false REPO_ROOT="$1" INSTALL_DIR="$2"\n'
                    'record_installed_commit "$3"', "_", str(source), str(install), commit], check=True)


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
    result = payload.run_install_payload(install, tier="tier0")
    assert result.returncode == 0, result.stderr
    # A file edited while the files were copied names no commit.
    version = source / "VERSION"
    before = version.read_text()
    version.write_text("edited")
    record(source, install, head)
    assert not (install / "REVISION").exists()
    version.write_text(before)
    record(source, install, head)
    served = subprocess.run([sys.executable, "-B", "-c", SERVE], cwd=install, capture_output=True,
                            text=True, timeout=60, env={**os.environ, "AGENTSTACK_HOME": str(install),
                                                        "AGENTSTACK_HOOKS_DIR": str(install / "hooks"),
                                                        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX})
    assert served.returncode == 0, served.stderr
    assert json.loads(served.stdout.strip().splitlines()[-1])["commit"] == head
