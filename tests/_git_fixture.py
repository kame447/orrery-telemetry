"""Keep fixture Git commands in their temporary repositories."""

import subprocess


def isolate_git_environment(monkeypatch):
    local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True)
    for name in local_vars.splitlines():
        monkeypatch.delenv(name, raising=False)
