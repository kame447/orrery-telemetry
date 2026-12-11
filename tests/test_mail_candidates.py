"""The standalone Mail inventory against an isolated deployment tree."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install.sh"
MCP_URL = "http://127.0.0.1:18765/mcp"


class Stack:
    def __init__(self, home: Path):
        self.home = home
        self.root = home / "custom Mail root"
        self.state = home / "Mail state"
        self.manifest = home / "install-state.json"
        self.pidfile = self.root / "runtime" / "agentstack-mail.pid"
        self.pidfile.parent.mkdir(parents=True)

    def candidate(self, name: str) -> Path:
        path = self.root / "candidates" / name / "venv"
        path.mkdir(parents=True)
        (path / "package").write_bytes(b"package")
        return path

    def render(self, candidate: Path, endpoint=MCP_URL, *, legacy=False, complete=True) -> Path:
        source_id = candidate.parent.name
        identity = "\0".join((source_id, str(candidate), endpoint, str(self.state)))
        render_id = hashlib.sha256(identity.encode()).hexdigest()[:20]
        folder = self.root / "renders" / f"{source_id}-{render_id}"
        folder.mkdir(parents=True)
        service_env = folder / "service.env"
        service_env.write_text("# example only\n")
        if complete:
            (folder / "run-agentstack-mail.sh").write_text("touch should-not-run\n")
        if not legacy:
            deployment = folder / "deployment.json"
            deployment.write_text(json.dumps({
                "kind": "orrery-mail-deployment-v1",
                "service_env": str(service_env),
                "state_root": str(self.state),
                "mcp_url": endpoint,
                "source_id": source_id,
                "candidate_venv": str(candidate),
                "enroll_bin": str(candidate / "bin" / "agentstack-enroll"),
            }))
            deployment.chmod(0o600)
        return service_env

    def install(self, active: tuple[Path, Path], rollback: tuple[Path, Path] | None = None):
        venv, service_env = active
        settings = {
            "AGENTSTACK_MAIL_DIR": self.root,
            "AGENTSTACK_MAIL_ENV": service_env,
            "AGENTSTACK_MCP_URL": MCP_URL,
        }
        (self.home / "env.sh").write_text(
            "".join(f"export {name}={shlex.quote(str(value))}\n" for name, value in settings.items())
        )
        mail = {
            "deployment_identified": True,
            "state_root": str(self.state),
            "service_env": str(service_env),
            "candidate_venv": str(venv),
        }
        if rollback:
            previous, previous_env = rollback
            mail["update"] = {
                "result": "switched",
                "previous_candidate_venv": str(previous),
                "previous_service_env": str(previous_env),
            }
        self.manifest.write_text(json.dumps({"agent_mail": mail}))

    def inventory(self):
        result = subprocess.run(
            ["/bin/bash", str(INSTALLER), "--list-mail-candidates"],
            env={"HOME": str(self.home.parent), "AGENTSTACK_HOME": str(self.home),
                 "AGENTSTACK_PYTHON": sys.executable, "PATH": "/usr/bin:/bin"},
            cwd=self.home, capture_output=True, text=True, check=True,
        )
        assert not result.stderr
        return json.loads(result.stdout)


def test_inventory_lists_grouped_renders_and_protects_install_references(tmp_path):
    stack = Stack(tmp_path / "isolated")
    live = stack.candidate("live")
    rollback = stack.candidate("rollback")
    running = stack.candidate("running")
    historic = stack.candidate("historic")
    incomplete = stack.candidate("incomplete")
    stack.candidate("no-render")
    stack.install((live, stack.render(live)), (rollback, stack.render(rollback)))
    running_env = stack.render(running)
    stack.pidfile.write_text(f"{os.getpid()}\n{running_env.with_name('run-agentstack-mail.sh')}\n")
    stack.render(incomplete, complete=False)
    first = stack.render(historic, legacy=True)
    second = stack.render(historic, "http://localhost:18865/mcp")
    outside = tmp_path / "outside"
    outside.write_bytes(b"x" * 1024)
    (historic / "outside").symlink_to(outside)

    result = stack.inventory()

    assert result["status"] == "complete"
    assert result["protected"] == {"active": 2, "rollback": 1, "unknown": 2}
    assert result["rollback_recorded"] is True
    group, = result["groups"]
    assert group["venv"]["path"] == str(historic)
    assert group["venv"]["apparent_bytes"] == len(b"package")
    by_path = {row["path"]: row for row in group["renders"]}
    assert set(by_path) == {str(first.parent), str(second.parent)}
    for service_env in (first, second):
        render = service_env.parent
        assert by_path[str(render)]["apparent_bytes"] == sum(p.stat().st_size for p in render.iterdir())
    for row in [group["venv"], *group["renders"]]:
        if row["created_at"] is not None:
            assert datetime.fromisoformat(row["created_at"]).utcoffset().total_seconds() == 0
        if hasattr(Path(row["path"]).stat(), "st_birthtime"):
            assert row["created_at"] is not None
    assert not (stack.home / "should-not-run").exists()


@pytest.mark.parametrize("broken", ["render", "runner", "rollback", "active"])
def test_inventory_withholds_groups_when_a_reference_cannot_be_located(tmp_path, broken):
    stack = Stack(tmp_path / "isolated")
    live = stack.candidate("live")
    previous = stack.candidate("previous")
    stack.install((live, stack.render(live)), (previous, stack.render(previous)))
    older = stack.render(stack.candidate("older"))
    if broken == "render":
        older.with_name("deployment.json").write_text('{"kind": "missing fields"}')
    elif broken == "runner":
        stack.pidfile.write_text(f"{os.getpid()}\n")
    else:
        manifest = json.loads(stack.manifest.read_text())
        if broken == "active":
            manifest["agent_mail"]["candidate_venv"] = str(previous)
        else:
            manifest["agent_mail"]["update"]["previous_candidate_venv"] = str(live)
        stack.manifest.write_text(json.dumps(manifest))

    result = stack.inventory()

    assert result == {
        "status": "protected",
        "reason": f"{broken}-reference-unconfirmed",
        "groups": [],
    }


def test_inventory_reports_when_no_rollback_is_recorded(tmp_path):
    stack = Stack(tmp_path / "isolated")
    live = stack.candidate("live")
    stack.install((live, stack.render(live)))
    stack.render(stack.candidate("historic"))

    result = stack.inventory()

    assert result["status"] == "complete"
    assert result["rollback_recorded"] is False
    assert len(result["groups"]) == 1
