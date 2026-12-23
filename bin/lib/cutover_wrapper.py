"""Thin production cutover wrapper integrating agentstack-scope-migrate."""

from __future__ import annotations

import argparse, json, os, plistlib, re, shlex, socket, stat, subprocess, sys, tempfile, time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

sys.dont_write_bytecode = True

EXIT_READY, EXIT_BLOCKED, EXIT_UNKNOWN = 0, 2, 3
SENTINEL_REL = Path("runtime/cutover-maintenance.json")
WRAPPER_LOCK_REL = Path("runtime/cutover-wrapper.lock")
BACKUPS_REL = Path("scope-migration-backups")
SAFE_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
DEFAULT_MCP_URL = "http://127.0.0.1:18765/mcp"
SESSION_RESTART_NOTE = ("Agent sessions are not stopped by this command: stop them before running and "
                        "start them again after the cutover completes.")
SESSION_ACTIVE_NOTE = ("Stop these before running again. If something restarts them automatically, "
                       "stop that too.")
ROLLBACK_CAUTION = "Once Mail is running again, this tool cannot roll the cutover back."
ROLE_MAP = {"ORRERY Mail": ("mail-server", True), "agent-mail-autostart": ("mail-autostart", False), "mail-watcher": ("mail-watcher", False)}
# Writers the wrapper never stops itself. A running one makes the offline
# apply refuse after the services are already down, so cmd_run must block on
# them before it stops anything.
UNMANAGED_WRITER_KINDS = frozenset({"harness-session", "tmux"})
# Restart requires both the child CLI outcome and matching backup evidence;
# the absence of a new manifest by itself does not prove that apply was safe.


class ServiceControlError(RuntimeError):
    """Raised when a managed service cannot be stopped, started, or verified."""


@dataclass(frozen=True)
class ManagedService:
    id: str
    kind: str
    target: str
    path: str = ""
    is_mail: bool = False


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
                return None
            data = json.loads(stream.read(1 << 20))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_sentinel(home: Path, phase: str, **extra: Any) -> Path:
    path = home / SENTINEL_REL
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError(f"Refusing to write sentinel through symlink: {path}")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    payload = {"active": True, "phase": phase, "pid": os.getpid(),
               "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               **{k: v for k, v in extra.items() if v not in (None, "")}}
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write((json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            stream.flush()
            os.fchmod(stream.fileno(), 0o600)
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path

def clear_sentinel(home: Path) -> None:
    (home / SENTINEL_REL).unlink(missing_ok=True)


def ordered_for_stop(services: list[ManagedService]) -> list[ManagedService]:
    return sorted(services, key=lambda s: (2 if s.is_mail else 0 if (s.id == "mail-autostart" or s.target.endswith(".timer")) else 1, s.id))

def ordered_for_start(services: list[ManagedService]) -> list[ManagedService]:
    return sorted(services, key=lambda s: (0 if s.is_mail else 2 if (s.id == "mail-autostart" or s.target.endswith(".timer")) else 1, s.id))


def discover_services(home: Path, plan: dict[str, Any] | None = None) -> list[ManagedService]:
    found: dict[str, ManagedService] = {}
    for entry in (_read_json_safe(home / "install-state.json") or {}).get("services") or []:
        if not isinstance(entry, dict):
            continue
        kind, role, path = str(entry.get("kind") or ""), str(entry.get("role") or ""), str(entry.get("path") or "")
        target = str(entry.get("label") or entry.get("unit") or entry.get("pidfile") or "")
        if role in ROLE_MAP:
            sid, is_mail = ROLE_MAP[role]
            found[sid] = ManagedService(sid, kind or "nohup", target, path, is_mail)
        elif kind in {"launchd", "systemd-user", "nohup"} and target:
            found["dashboard"] = ManagedService("dashboard", kind, target, path)
    bridge = (_read_json_safe(home / "integrations/codex_app/install-state.json") or {}).get("service")
    if isinstance(bridge, dict) and bridge.get("kind") in {"launchd", "systemd-user"}:
        target = str(bridge.get("label") or bridge.get("unit") or "")
        if target:
            found["codex-app-bridge"] = ManagedService("codex-app-bridge", str(bridge["kind"]), target, str(bridge.get("path") or ""))
    if isinstance(plan, dict):
        mail = plan.get("mail") or {}
        if mail.get("managed") and "mail-server" not in found:
            found["mail-server"] = ManagedService("mail-server", "nohup", str(mail.get("pidfile") or ""), "", True)
        writers = [w for w in plan.get("writers") or [] if isinstance(w, dict)]
        live_nohup_dashboard = any(
            w.get("id") == "dashboard" and w.get("kind") in {"nohup", "pidfile"}
            and w.get("state") == "running"
            for w in writers
        )
        for w in writers:
            if w.get("kind") not in {"launchd", "systemd-user"} or w.get("state") == "stopped":
                continue
            wid = str(w.get("id") or "")
            if not wid:
                continue
            kind = str(w["kind"])
            existing = found.get("dashboard")
            if (not live_nohup_dashboard
                    and wid.endswith((".agentdashboard", ".agentdashboard.service"))
                    and existing is not None and existing.kind in {"nohup", "pidfile"}):
                found["dashboard"] = ManagedService(
                    "dashboard", kind, wid, str(w.get("path") or ""))
                continue
            if wid not in found and not any(
                    svc.kind == kind and svc.target == wid for svc in found.values()):
                found[wid] = ManagedService(wid, kind, wid, str(w.get("path") or ""))
    return ordered_for_stop(list(found.values()))


class SystemServiceController:
    """Platform-native launchd (Darwin) and systemd-user (Linux) controller."""

    def __init__(self, *, platform: str | None = None, run_cmd=subprocess.run,
                 sleep=time.sleep, timeout: float = 30.0, poll_interval: float = 0.1) -> None:
        self._platform, self._run, self._sleep = platform or sys.platform, run_cmd, sleep
        self._timeout, self._poll = timeout, poll_interval

    def list_services(self, home: Path, plan: dict[str, Any] | None = None) -> list[ManagedService]:
        return discover_services(home, plan)

    def _run_checked(self, cmd: list[str], err: str, *, env: dict[str, str] | None = None, timeout: float = 15) -> None:
        proc = self._run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise ServiceControlError(f"{err}: {detail}" if detail else err)

    def _wait_launchd_unloaded(self, domain: str, label: str) -> None:
        expected = f'Could not find service "{label}" in domain for user gui: {domain.split("/", 1)[1]}'
        deadline, absent, env = time.monotonic() + self._timeout, 0, dict(os.environ, LC_ALL="C")
        while True:
            proc = self._run(["launchctl", "print", f"{domain}/{label}"], capture_output=True, text=True, timeout=10, env=env)
            if proc.returncode == 0:
                absent = 0
            elif proc.returncode == 113 and expected in proc.stderr.splitlines():
                absent += 1
                if absent >= 2:
                    return
                continue
            else:
                raise ServiceControlError(f"launchd unobservable for {label} (exit {proc.returncode})")
            if time.monotonic() >= deadline:
                raise ServiceControlError(f"Timed out waiting for launchd job {label} to unload")
            self._sleep(self._poll)

    def _wait_systemd_inactive(self, unit: str) -> None:
        deadline = time.monotonic() + self._timeout
        while True:
            proc = self._run(["systemctl", "--user", "show", "--property=ActiveState", "--value", "--", unit],
                             capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                raise ServiceControlError(f"systemctl could not observe {unit}")
            if proc.stdout.strip() in {"inactive", "failed", ""}:
                return
            if time.monotonic() >= deadline:
                raise ServiceControlError(f"Timed out waiting for systemd unit {unit} to stop ({proc.stdout.strip()})")
            self._sleep(self._poll)

    def _launchd_job_is_one_shot(self, svc: ManagedService) -> bool:
        if svc.id == "mail-autostart":
            return True
        if not svc.path:
            return False
        try:
            definition = plistlib.loads(Path(svc.path).read_bytes())
        except (OSError, ValueError, ExpatError):
            return False
        return isinstance(definition, dict) and definition.get("KeepAlive") is False

    def _wait_launchd_running(self, domain: str, label: str, *,
                              one_shot: bool = False) -> None:
        deadline = time.monotonic() + min(self._timeout, 5.0)
        while True:
            proc = self._run(["launchctl", "print", f"{domain}/{label}"], capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                if re.search(r"^\s*pid = [1-9]\d*", proc.stdout, re.M):
                    return
                if one_shot and re.search(
                        r"^\s*runs = [1-9]\d*\s*$", proc.stdout, re.M) and re.search(
                        r"^\s*last exit code = 0\s*$", proc.stdout, re.M):
                    return
            if time.monotonic() >= deadline:
                raise ServiceControlError(f"{label} did not start")
            self._sleep(self._poll)

    def _dispatch(self, home: Path, svc: ManagedService, action: str) -> None:
        if svc.is_mail and svc.kind in {"nohup", "pidfile", "mailctl", ""}:
            root = Path(__file__).resolve().parents[2]
            cli = next((p for p in (home / "bin/agentstack-mailctl", root / "bin/agentstack-mailctl") if p.is_file()), None)
            if cli is None:
                raise ServiceControlError("agentstack-mailctl is missing")
            self._run_checked([str(cli), action], f"Failed to {action} Mail", env=dict(os.environ, AGENTSTACK_HOME=str(home)), timeout=210 if action == "start" else self._timeout)
            return
        if svc.kind in {"nohup", "pidfile"} and not svc.is_mail:
            # A supervised-background Dashboard is recorded by pidfile, not by
            # a launchd label or systemd unit. Its own controller owns the
            # start/stop semantics, including the pidfile and env.sh settings.
            cli = home / "dashboard/agentctl.sh"
            if not cli.is_file():
                raise ServiceControlError("dashboard/agentctl.sh is missing")
            self._run_checked([str(cli), action], f"Failed to {action} dashboard",
                              env=dict(os.environ, AGENTSTACK_HOME=str(home)), timeout=self._timeout)
            return
        if not svc.target or not SAFE_UNIT_RE.fullmatch(svc.target):
            raise ServiceControlError(f"Unsafe service identifier: {svc.target!r}")
        if svc.kind == "launchd" or self._platform == "darwin":
            domain = f"gui/{os.getuid()}"
            if action == "stop":
                self._run(["launchctl", "bootout", f"{domain}/{svc.target}"], capture_output=True, text=True, timeout=15)
                self._wait_launchd_unloaded(domain, svc.target)
            elif not svc.path:
                raise ServiceControlError(f"Missing plist path for launchd job {svc.target}")
            else:
                loaded = self._run(["launchctl", "print", f"{domain}/{svc.target}"],
                                   capture_output=True, text=True, timeout=10)
                if loaded.returncode == 0:
                    self._run(["launchctl", "bootout", f"{domain}/{svc.target}"],
                              capture_output=True, text=True, timeout=15)
                    self._wait_launchd_unloaded(domain, svc.target)
                self._run_checked(["launchctl", "bootstrap", domain, svc.path],
                                  f"Failed to bootstrap {svc.target}")
                self._run_checked(["launchctl", "kickstart", f"{domain}/{svc.target}"],
                                  f"Failed to kickstart {svc.target}", timeout=15)
                self._wait_launchd_running(
                    domain, svc.target, one_shot=self._launchd_job_is_one_shot(svc))
        elif svc.kind == "systemd-user":
            self._run_checked(["systemctl", "--user", action, "--", svc.target], f"Failed to {action} {svc.target}")
            if action == "stop":
                self._wait_systemd_inactive(svc.target)
                if svc.target.endswith(".timer"):
                    unit = svc.target.removesuffix(".timer") + ".service"
                    self._run(["systemctl", "--user", "stop", "--", unit], capture_output=True, text=True, timeout=15)
                    self._wait_systemd_inactive(unit)
        else:
            raise ServiceControlError(f"Unsupported service kind {svc.kind!r} for {svc.id}")

    def stop_service(self, home: Path, service: ManagedService) -> None:
        self._dispatch(home, service, "stop")

    def start_service(self, home: Path, service: ManagedService) -> None:
        self._dispatch(home, service, "start")

    def wait_mail_ready(self, home: Path, mcp_url: str, timeout: float = 15.0) -> None:
        parts = urlsplit(mcp_url)
        host = parts.hostname or "127.0.0.1"
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ServiceControlError(f"Refusing non-loopback Mail endpoint: {mcp_url}")
        port, deadline = parts.port or (443 if parts.scheme == "https" else 80), time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=0.4):
                    return
            except OSError:
                self._sleep(self._poll)
        raise ServiceControlError(f"Mail did not become ready at {mcp_url} within {timeout:.1f}s")


def _default_cli_runner(cli: Path, args: list[str], *,
                        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    timeout = None if args and args[0] in {"apply", "rollback"} else 120
    return subprocess.run([str(cli), *args], capture_output=True, text=True, timeout=timeout, env=env)

def _scope_cli(home: Path) -> Path:
    checkout = Path(__file__).resolve().parents[2] / "bin/agentstack-scope-migrate"
    return checkout if checkout.is_file() else home / "bin/agentstack-scope-migrate"

def _scope_root(home: Path) -> Path:
    # scope_migrate.py derives its checkout root from bin/lib/scope_migrate.py.
    return _scope_cli(home).parent.parent

def _mail_venv_python(home: Path) -> Path | None:
    agent_mail = (_read_json_safe(home / "install-state.json") or {}).get("agent_mail")
    venv = agent_mail.get("candidate_venv") if isinstance(agent_mail, dict) else None
    if not isinstance(venv, str) or not venv:
        return None
    python = Path(venv) / "bin/python"
    return python if python.is_file() and os.access(python, os.X_OK) else None

def _scope_python(home: Path) -> Path:
    # env.sh records AGENTSTACK_PYTHON as the system interpreter, so prefer
    # the Mail virtualenv recorded by install.sh before that default.
    venv_python = _mail_venv_python(home)
    if venv_python is not None:
        return venv_python
    configured = os.environ.get("AGENTSTACK_PYTHON", "")
    if configured:
        candidate = Path(configured)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return Path(sys.executable)

def _scope_env(home: Path, python: Path | None = None) -> dict[str, str]:
    env = dict(os.environ, AGENTSTACK_HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    env["AGENTSTACK_PYTHON"] = str(python or _scope_python(home))
    return env

def _payload_blocker(home: Path) -> str:
    """Why the installed apply/rollback payload cannot run, or an empty string."""
    root = _scope_root(home)
    for rel in ("scripts/lib/scope_migrate_apply.py", "bin/lib/scope_migrate.py",
                "bin/lib/scope_migrate_data.py", "bin/lib/scope_migrate_signals.py"):
        if not (root / rel).is_file():
            return (f"the installed cutover payload is incomplete ({rel}); re-run "
                    "scripts/install.sh for this checkout before stopping any service.")
    python = _scope_python(home)
    probe = ("import sys\nroot = sys.argv[1]\nsys.path[:0] = [root, root + '/packages/agentstack_mail/src']\n"
             "import scripts.lib.scope_migrate_apply\n")
    try:
        proc = subprocess.run([str(python), "-B", "-c", probe, str(root)], capture_output=True, text=True,
                              timeout=30, env=_scope_env(home, python))
    except (OSError, subprocess.SubprocessError) as exc:
        return (f"apply/rollback cannot start {python} ({type(exc).__name__}); re-run "
                "scripts/install.sh to record a usable Mail virtualenv before stopping any service.")
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        reason = lines[-1] if lines else f"exit {proc.returncode}"
        return (f"apply/rollback cannot import from {root} with {python} ({reason}); re-run "
                "scripts/install.sh to record a usable Mail virtualenv before stopping any service.")
    return ""

def _service_blocker(home: Path, services: list[ManagedService]) -> str:
    """Why a planned service cannot be stopped and restarted, or an empty string."""
    root = Path(__file__).resolve().parents[2]
    for svc in services:
        if svc.is_mail:
            if svc.kind not in {"nohup", "pidfile", "mailctl", ""}:
                return f"Mail service kind {svc.kind!r} is not supported."
            if not any(p.is_file() and os.access(p, os.X_OK)
                       for p in (home / "bin/agentstack-mailctl", root / "bin/agentstack-mailctl")):
                return "agentstack-mailctl is missing; re-run scripts/install.sh before stopping any service."
            continue
        if svc.kind in {"nohup", "pidfile"}:
            cli = home / "dashboard/agentctl.sh"
            if not cli.is_file() or not os.access(cli, os.X_OK):
                return "dashboard/agentctl.sh is missing; re-run scripts/install.sh before stopping any service."
            continue
        if svc.kind not in {"launchd", "systemd-user"}:
            return f"Unsupported service kind {svc.kind!r} for {svc.id}."
        if not svc.target or not SAFE_UNIT_RE.fullmatch(svc.target):
            return f"Unsafe service identifier: {svc.target!r}."
        if svc.kind == "launchd" and not svc.path:
            return f"Missing plist path for launchd job {svc.target}."
    return ""

def _run_scope(home: Path, args: list[str], cli_runner) -> subprocess.CompletedProcess[str]:
    cli = _scope_cli(home)
    if cli_runner is _default_cli_runner:
        env = _scope_env(home) if args and args[0] in {"apply", "rehearse", "rollback"} else None
        return cli_runner(cli, args, env=env)
    return cli_runner(cli, args)


def _rehearse(home: Path, canonical_project_id: int | None, cli_runner) -> subprocess.CompletedProcess[str]:
    args = ["rehearse", "--home", str(home)] + (
        ["--canonical-project-id", str(canonical_project_id)] if canonical_project_id is not None else [])
    return _run_scope(home, args, cli_runner)

def _mcp_url_for(home: Path, plan: dict[str, Any] | None) -> str:
    for src in ((plan.get("mail") if isinstance(plan, dict) else None), _read_json_safe(home / "connections/local.json")):
        if isinstance(src, dict) and isinstance(src.get("mcp_url"), str) and src["mcp_url"]:
            return src["mcp_url"]
    return DEFAULT_MCP_URL

def _verified_backup_snapshot(home: Path) -> dict[Path, dict[str, Any]] | None:
    """Read only direct run directories; uncertainty is not evidence of safety."""
    parent = home / BACKUPS_REL
    try:
        if parent.is_symlink():
            return None
        if not parent.exists():
            return {}
        if not parent.is_dir():
            return None
        result = {}
        for child in parent.iterdir():
            if not child.name.startswith("run-"):
                continue
            if child.is_symlink() or not child.is_dir():
                return None
            record = _read_json_safe(child / "manifest.json")
            if (record is None or type(record.get("schema_version")) is not int
                    or record["schema_version"] != 1 or record.get("home") != str(home)
                    or record.get("phase") not in {"publishing", "committed", "rolled-back"}):
                return None
            result[child] = record
        return result
    except (OSError, TypeError, ValueError):
        return None


def _terminal_backup_matches(home: Path, before: dict | None, backup: str, phase: str) -> bool:
    if before is None or not backup:
        return False
    path = Path(backup)
    after = _verified_backup_snapshot(home)
    if after is None or path in before or path.parent != home / BACKUPS_REL:
        return False
    if set(after) - set(before) != {path} or any(after.get(k) != v for k, v in before.items()):
        return False
    return after[path]["phase"] == phase and all(
        record["phase"] != "publishing" for record in after.values())


def _find_publishing_backup(home: Path) -> str:
    records = _verified_backup_snapshot(home)
    if records is None:
        return ""
    publishing = [path for path, record in records.items() if record["phase"] == "publishing"]
    return str(publishing[0]) if len(publishing) == 1 else ""


def _unmanaged_running_writers(plan: dict[str, Any], services: list[ManagedService]) -> list[dict[str, Any]]:
    """Running writers that this wrapper will not stop during the cutover."""
    planned_ids = {svc.id for svc in services}
    planned_pairs = {(svc.kind, svc.target) for svc in services}
    active = []
    for writer in plan.get("writers") or []:
        if not isinstance(writer, dict) or writer.get("state") != "running":
            continue
        kind = str(writer.get("kind") or "")
        identifier = str(writer.get("id") or "")
        if (kind in UNMANAGED_WRITER_KINDS or kind.endswith("-persistent")
                or (identifier not in planned_ids and (kind, identifier) not in planned_pairs)):
            active.append(writer)
    return active

def _writer_display(writer: dict[str, Any]) -> str:
    if str(writer.get("kind") or "") == "harness-session":
        harness = str(writer.get("role") or "")
        return f"harness {harness}" if harness else "harness session"
    return str(writer.get("path") or writer.get("detail") or writer.get("kind") or "writer")

def _emit_active_writers(home: Path, writers: list[dict[str, Any]], *, json_output: bool,
                          stage: str | None = None) -> None:
    payload = {
        "status": "BLOCKED", "reason": "CUTOVER_ACTIVE_WRITER", "home": str(home),
        "active_writers": [{"id": str(writer.get("id") or ""), "kind": str(writer.get("kind") or ""),
                            "path": str(writer.get("path") or ""),
                            "harness": str(writer.get("role") or "")} for writer in writers],
    }
    if stage is not None:
        payload["stage"] = stage
    lines = ["cutover: blocked (CUTOVER_ACTIVE_WRITER)",
             "  running writers this command does not stop:"]
    lines += [f"  - {writer.get('id')}: {_writer_display(writer)}" for writer in writers]
    lines.append(f"  {SESSION_ACTIVE_NOTE}")
    if stage is not None:
        lines.append(f"  stage: {stage}")
    _emit(payload, lines, json_output=json_output, err=True)

def _parse_apply_outcome(home: Path, rc: int, stdout: str, stderr: str) -> tuple[str, str, str]:
    out, err = stdout.strip(), stderr.strip()
    if out.startswith("{"):
        try:
            data = json.loads(out)
            if isinstance(data, dict) and isinstance(data.get("status"), str):
                return data["status"], str(data.get("backup") or ""), str(data.get("detail") or err or out)
        except ValueError:
            pass
    text = out if rc == 0 else (err or out)
    m = re.search(r"\(([^()\r\n]+)\)\s*$", text)
    raw_backup = m.group(1).strip() if m else ""
    backup = raw_backup if (raw_backup and os.path.isabs(raw_backup)) else ""
    if rc == 0:
        if out == "ALREADY_INSTANCE":
            return "ALREADY_INSTANCE", "", out
        return ("CUTOVER_COMPLETE", backup, out) if out.startswith("CUTOVER_COMPLETE") else ("AMBIGUOUS", _find_publishing_backup(home), text)
    if text.startswith("CUTOVER_ROLLED_BACK"):
        return "CUTOVER_ROLLED_BACK", backup, text
    if text.startswith("CUTOVER_RECOVERY_REQUIRED"):
        return "CUTOVER_RECOVERY_REQUIRED", backup or _find_publishing_backup(home), text
    return "AMBIGUOUS", backup or _find_publishing_backup(home), text

def _rollback_cmd(home: Path, backup: str) -> str:
    return f"bin/agentstack-cutover rollback --home {shlex.quote(str(home))} --backup {shlex.quote(backup)}"


def _mail_start_cmd(home: Path) -> str:
    return f"AGENTSTACK_HOME={shlex.quote(str(home))} {shlex.quote(str(home / 'bin/agentstack-mailctl'))} start"


def _service_start_cmd(home: Path, service: ManagedService) -> str:
    if service.kind in {"nohup", "pidfile"}:
        return f"AGENTSTACK_HOME={shlex.quote(str(home))} {shlex.quote(str(home / 'dashboard/agentctl.sh'))} start"
    if not service.target or not SAFE_UNIT_RE.fullmatch(service.target):
        return ""
    if service.kind == "launchd":
        return f"launchctl bootstrap gui/$(id -u) {shlex.quote(service.path)}" if service.path else ""
    if service.kind == "systemd-user":
        return f"systemctl --user start -- {shlex.quote(service.target)}"
    return ""


def _recovery_steps(home: Path, services: list[ManagedService] | None) -> list[str]:
    """Commands that bring back every stopped service, Mail and its marker first."""
    services = services or []
    steps = [_mail_start_cmd(home)] if any(svc.is_mail for svc in services) else []
    for svc in ordered_for_start(services):
        if svc.is_mail:
            continue
        command = _service_start_cmd(home, svc)
        if command:
            steps.append(command)
    steps.append(f"rm -f {shlex.quote(str(home / SENTINEL_REL))}")
    return steps

def _emit(payload: dict[str, Any], lines: list[str], *, json_output: bool, err: bool = False) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) if json_output else "\n".join(lines),
          file=sys.stderr if (err and not json_output) else sys.stdout)

def _fail_recovery(home: Path, status: str, backup: str, error: str, *, json_output: bool, exit_code: int,
                   services: list[ManagedService] | None = None, rollback: bool = True) -> int:
    cmd = _rollback_cmd(home, backup) if backup and rollback and backup == _find_publishing_backup(home) else ""
    write_sentinel(home, "recovery_required", backup=backup, error=error)
    payload = {"status": status, "home": str(home), "backup": backup, "error": error,
               "rollback_command": cmd, "recovery_steps": []}
    lines = [f"cutover: recovery required ({error})",
             "  services remain stopped and maintenance sentinel is active."]
    if cmd:
        lines.append(f"  rollback: {cmd}")
    else:
        backup_dir = shlex.quote(str(home / BACKUPS_REL))
        steps = _recovery_steps(home, services)
        if not rollback:
            payload["recovery_steps"] = steps
            lines.append("  no rollback is advised after this point; start the remaining services:")
            lines += [f"    {index}. {step}" for index, step in enumerate(steps, 1)]
        else:
            lines += [f"  a backup may have been written, but no publishing backup could be identified under {backup_dir}.",
                      "  inspect that folder before restoring services; the rollback procedure depends on what it holds."]
    _emit(payload, lines, json_output=json_output, err=True)
    return exit_code

def _run_preflight(home: Path, cli_runner) -> tuple[int, dict[str, Any]]:
    proc = _run_scope(home, ["plan", "--home", str(home), "--json", "--for-cutover", "--mail-mode", "auto"], cli_runner)
    try:
        plan = json.loads(proc.stdout)
        cutover = plan.get("cutover") if isinstance(plan, dict) else None
        if not isinstance(cutover, dict):
            raise ValueError("missing cutover decision")
        result, code = cutover.get("result"), cutover.get("exit_code")
        expected = {"ready": EXIT_READY, "not-needed": EXIT_READY,
                    "blocked": EXIT_BLOCKED, "unknown": EXIT_UNKNOWN}
        # --for-cutover returns the cutover decision's exit code, not the
        # top-level plan code. A crash or contradictory decision must never
        # authorize stopping writers, even if stdout contains valid JSON.
        if (not isinstance(result, str) or result not in expected
                or type(code) is not int or code != expected[result]
                or proc.returncode != code):
            raise ValueError("inconsistent cutover decision")
    except ValueError:
        return EXIT_UNKNOWN, {"result": "unknown", "exit_code": EXIT_UNKNOWN,
                              "cutover": {"result": "unknown", "reason": "PREFLIGHT_OUTPUT_INVALID", "exit_code": EXIT_UNKNOWN},
                              "reasons": [{"code": "PREFLIGHT_OUTPUT_INVALID", "message": proc.stderr.strip() or "Invalid or inconsistent preflight output.",
                                           "fix": "Inspect agentstack-scope-migrate plan output.", "severity": "unknown"}]}
    return code, plan

def _format_reasons(plan: dict[str, Any]) -> list[str]:
    return [line for item in (plan.get("reasons") or []) for line in (
        [f"  - {item.get('code', 'ISSUE')}: {item.get('message', '')}"] + ([f"    fix: {item['fix']}"] if item.get("fix") else []))]

def _start_services(home: Path, services: list[ManagedService], mcp_url: str, controller: Any) -> list[str]:
    started, failed = [], []
    for svc in ordered_for_start(services):
        try:
            controller.start_service(home, svc)
            if svc.is_mail:
                controller.wait_mail_ready(home, mcp_url)
            started.append(svc.id)
        except Exception:
            failed.append(svc.id)
    if failed:
        error = ServiceControlError("did not start: " + ", ".join(failed))
        error.started = started
        raise error
    return started


def cmd_preflight(home: Path, *, json_output: bool, cli_runner=_default_cli_runner) -> int:
    code, plan = _run_preflight(home, cli_runner)
    cutover = plan.get("cutover") or {}
    lines = [f"cutover-preflight: {cutover.get('result', 'unknown')} ({cutover.get('reason', 'UNKNOWN')})",
             f"  home: {home}", f"  scope: {(plan.get('database') or {}).get('scope_mode', 'unknown')}"] + _format_reasons(plan)
    _emit(plan, lines, json_output=json_output, err=code != EXIT_READY)
    return code


def _lock_blocked(home: Path, reason: str, *, json_output: bool) -> int:
    _emit({"status": "BLOCKED", "reason": reason, "home": str(home)},
          [f"cutover: blocked ({reason})"], json_output=json_output, err=True)
    return EXIT_BLOCKED


def _exclusive_wrapper(home: Path, action, *, json_output: bool) -> int:
    """Serialize wrapper operations without locking the child CLI's home inode."""
    import fcntl

    path = home / WRAPPER_LOCK_REL
    fd = None
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        directory = path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o022):
            raise OSError("unsafe runtime directory")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise OSError("unsafe wrapper lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise OSError("wrapper lock replaced")
    except BlockingIOError:
        if fd is not None:
            os.close(fd)
        return _lock_blocked(home, "CUTOVER_BUSY", json_output=json_output)
    except OSError:
        if fd is not None:
            os.close(fd)
        return _lock_blocked(home, "CUTOVER_LOCK_UNSAFE", json_output=json_output)
    try:
        return action()
    finally:
        # Never unlink: another process could already have opened this inode.
        os.close(fd)


def cmd_run(home: Path, *, canonical_project_id: int | None = None, dry_run: bool = False,
            json_output: bool = False, controller: Any = None, cli_runner=_default_cli_runner,
            _locked: bool = False) -> int:
    if not dry_run:
        lock = home / WRAPPER_LOCK_REL
        if not _locked and (lock.exists() or lock.is_symlink()):
            return _exclusive_wrapper(home, lambda: cmd_run(home, canonical_project_id=canonical_project_id,
                json_output=json_output, controller=controller, cli_runner=cli_runner, _locked=True), json_output=json_output)
        marker = home / SENTINEL_REL
        if marker.exists() or marker.is_symlink():
            return _lock_blocked(home, "CUTOVER_MAINTENANCE_PRESENT", json_output=json_output)
    ctrl = controller or SystemServiceController()
    code, plan = _run_preflight(home, cli_runner)
    cutover = plan.get("cutover") or {}
    admission, reason = cutover.get("result", "unknown"), cutover.get("reason", "")
    if code == EXIT_READY and admission == "not-needed":
        _emit({"status": "NOT_NEEDED", "reason": reason, "home": str(home)}, [f"cutover: not-needed ({reason})"], json_output=json_output)
        return EXIT_READY
    if code != EXIT_READY or admission != "ready":
        _emit({"status": admission.upper(), "reason": reason, "home": str(home), "reasons": plan.get("reasons") or []},
              [f"cutover: {admission} ({reason})"] + _format_reasons(plan), json_output=json_output, err=True)
        return code if code != EXIT_READY else EXIT_UNKNOWN
    stop_plan = ordered_for_stop(ctrl.list_services(home, plan))
    if cli_runner is _default_cli_runner:
        blocker = _payload_blocker(home)
        if blocker:
            _emit({"status": "BLOCKED", "reason": "CUTOVER_SOURCE_REQUIRED", "home": str(home), "error": blocker},
                  ["cutover: blocked (CUTOVER_SOURCE_REQUIRED)", f"  {blocker}"], json_output=json_output, err=True)
            return EXIT_BLOCKED
    blocker = _service_blocker(home, stop_plan)
    if blocker:
        _emit({"status": "BLOCKED", "reason": "CUTOVER_SERVICE_UNSUPPORTED", "home": str(home), "error": blocker},
              ["cutover: blocked (CUTOVER_SERVICE_UNSUPPORTED)", f"  {blocker}"], json_output=json_output, err=True)
        return EXIT_BLOCKED
    active_writers = _unmanaged_running_writers(plan, stop_plan)
    if active_writers:
        stage = None
        if dry_run and cli_runner is _default_cli_runner:
            staged = _rehearse(home, canonical_project_id, cli_runner)
            detail = (staged.stderr or staged.stdout).strip()
            stage = "ok" if staged.returncode == 0 else (
                detail.splitlines()[0] if detail else f"exit {staged.returncode}")
        _emit_active_writers(home, active_writers, json_output=json_output, stage=stage)
        return EXIT_BLOCKED
    if not dry_run and not _locked:
        return _exclusive_wrapper(home, lambda: cmd_run(home, canonical_project_id=canonical_project_id,
            json_output=json_output, controller=controller, cli_runner=cli_runner, _locked=True), json_output=json_output)
    if cli_runner is _default_cli_runner:
        staged = _rehearse(home, canonical_project_id, cli_runner)
        if staged.returncode != 0:
            detail = (staged.stderr or staged.stdout).strip() or f"exit {staged.returncode}"
            _emit({"status": "BLOCKED", "reason": "CUTOVER_STAGE_FAILED", "home": str(home), "detail": detail},
                  ["cutover: blocked (CUTOVER_STAGE_FAILED)",
                   f"  the apply stage failed on a copy before stopping services: {detail}"],
                  json_output=json_output, err=True)
            return EXIT_BLOCKED
    apply_args = ["apply", "--home", str(home), "--writers-stopped"] + (
        ["--canonical-project-id", str(canonical_project_id)] if canonical_project_id is not None else [])
    if dry_run:
        payload = {"status": "DRY_RUN", "home": str(home), "stage": "ok", "caution": ROLLBACK_CAUTION,
                   "stop_order": [s.id for s in stop_plan],
                   "apply_args": apply_args, "restart_order": [s.id for s in ordered_for_start(stop_plan)]}
        _emit(payload, [f"cutover: dry-run ({home})", "  stage: ok",
                        f"  stop: {', '.join(payload['stop_order']) or '(none)'}",
                        f"  apply: agentstack-scope-migrate {' '.join(apply_args)}",
                        f"  restart: {', '.join(payload['restart_order']) or '(none)'}",
                        SESSION_RESTART_NOTE, ROLLBACK_CAUTION], json_output=json_output)
        return EXIT_READY
    mcp_url, stopped = _mcp_url_for(home, plan), []
    write_sentinel(home, "cutover")
    try:
        for svc in stop_plan:
            stopped.append(svc)
            ctrl.stop_service(home, svc)
    except Exception as exc:
        try:
            restored = _start_services(home, stopped, mcp_url, ctrl)
            clear_sentinel(home)
        except Exception as restore_exc:
            return _fail_recovery(home, "STOP_RESTORE_FAILED", "", f"stop failed: {exc}; restore failed: {restore_exc}",
                                  json_output=json_output, exit_code=EXIT_UNKNOWN, services=stopped,
                                  rollback=_verified_backup_snapshot(home) != {})
        _emit({"status": "STOP_FAILED", "error": str(exc), "restored": restored},
              [f"cutover: aborted before apply; failed to stop writers: {exc}"], json_output=json_output, err=True)
        return EXIT_BLOCKED
    try:
        known_backups = _verified_backup_snapshot(home)
        proc = _run_scope(home, apply_args, cli_runner)
        status, backup, detail = _parse_apply_outcome(home, proc.returncode, proc.stdout, proc.stderr)
        if proc.returncode != 0 and status in {"AMBIGUOUS", "APPLY_BLOCKED"}:
            observed_backups = _verified_backup_snapshot(home)
            # A crash, signal, unverified result or malformed output is not a
            # pre-publication refusal. The absence of a new manifest alone
            # cannot authorize restarting writers. Accept only the known CLI
            # refusal contract and corroborate it with unchanged records.
            if (proc.returncode == EXIT_BLOCKED and not proc.stdout.strip()
                    and re.fullmatch(r"PLAN_BLOCKED(?: \([A-Z0-9_, ]+\))?", proc.stderr.strip())
                    and not backup and known_backups is not None
                    and observed_backups == known_backups
                    and all(record["phase"] != "publishing" for record in known_backups.values())):
                status, backup = "APPLY_BLOCKED", ""
            else:
                status, backup = "AMBIGUOUS", _find_publishing_backup(home)
    except KeyboardInterrupt:
        return _fail_recovery(home, "CUTOVER_RECOVERY_REQUIRED", _find_publishing_backup(home), "interrupted",
                              json_output=json_output, exit_code=130, services=stopped)
    if status == "ALREADY_INSTANCE":
        # The official CLI verifies the installed DB and descriptor before
        # returning this exact no-op result. A claimed no-op must not bypass
        # the wrapper's independent backup and descriptor checks.
        if __package__:
            from .instance_scope import read_scope
        else:
            from instance_scope import read_scope
        try:
            descriptor_ok = read_scope(home) is not None
        except (OSError, ValueError):
            descriptor_ok = False
        observed_backups = _verified_backup_snapshot(home)
        if (proc.returncode != 0 or proc.stdout.strip() != "ALREADY_INSTANCE"
                or proc.stderr.strip() or backup or not descriptor_ok
                or known_backups is None or observed_backups != known_backups
                or any(record["phase"] == "publishing" for record in known_backups.values())):
            detail = "already-instance evidence is missing or inconsistent"
            write_sentinel(home, "recovery_required", error=detail)
            _emit({"status": "CUTOVER_RECOVERY_REQUIRED", "home": str(home), "error": detail,
                   "rollback_command": "", "recovery_steps": []},
                  ["cutover: recovery required (" + detail + ")",
                   "  services remain stopped; verify backup and installed state manually."],
                  json_output=json_output, err=True)
            return EXIT_UNKNOWN
    if status in {"CUTOVER_COMPLETE", "CUTOVER_ROLLED_BACK"}:
        expected_phase = "committed" if status == "CUTOVER_COMPLETE" else "rolled-back"
        # The production apply CLI returns exact text on one stream, with
        # exit 0 for committed and exit 2 for a verified automatic rollback.
        # A manifest cannot resolve contradictory or non-contract output.
        out, err = proc.stdout.strip(), proc.stderr.strip()
        if status == "CUTOVER_COMPLETE":
            outcome_ok = (proc.returncode == EXIT_READY and not err
                          and out == f"CUTOVER_COMPLETE ({backup})")
        else:
            outcome_ok = (proc.returncode == EXIT_BLOCKED and not out
                          and re.fullmatch(r"CUTOVER_ROLLED_BACK: [^\r\n]+ \("
                                           + re.escape(backup) + r"\)", err) is not None)
        if (not outcome_ok
                or not _terminal_backup_matches(home, known_backups, backup, expected_phase)):
            status, backup, detail = "AMBIGUOUS", "", "terminal backup evidence is missing or inconsistent"
            # Do not use generic recovery instructions when terminal evidence is unknown.
            write_sentinel(home, "recovery_required", error=detail)
            _emit({"status": "CUTOVER_RECOVERY_REQUIRED", "home": str(home), "error": detail,
                   "rollback_command": "", "recovery_steps": []},
                  ["cutover: recovery required (" + detail + ")",
                   "  services remain stopped; verify backup and installed state manually."],
                  json_output=json_output, err=True)
            return EXIT_UNKNOWN
    if status == "APPLY_BLOCKED" and proc.returncode == 0:
        # A success exit contradicts a claimed pre-publication refusal.
        # Unchanged manifests alone do not resolve that contradictory outcome.
        detail = "apply-blocked outcome contradicts successful exit"
        write_sentinel(home, "recovery_required", error=detail)
        _emit({"status": "CUTOVER_RECOVERY_REQUIRED", "home": str(home), "error": detail,
               "rollback_command": "", "recovery_steps": []},
              ["cutover: recovery required (" + detail + ")",
               "  services remain stopped; verify backup and installed state manually."],
              json_output=json_output, err=True)
        return EXIT_UNKNOWN
    if status == "APPLY_BLOCKED":
        reason = "CUTOVER_APPLY_BLOCKED"
        try:
            restarted = _start_services(home, stopped, mcp_url, ctrl)
        except Exception as exc:
            return _fail_recovery(home, "RESTART_FAILED", "", f"{detail}; restart failed: {exc}",
                                  json_output=json_output, exit_code=EXIT_UNKNOWN, services=stopped, rollback=False)
        clear_sentinel(home)
        _emit({"status": "BLOCKED", "reason": reason, "home": str(home), "detail": detail, "backup": "",
               "restarted": restarted},
              [f"cutover: blocked ({reason})", f"  apply refused before writing: {detail}",
               f"  restarted: {', '.join(restarted) or '(none)'}",
               "  no backup was created; nothing was published."],
              json_output=json_output, err=True)
        return EXIT_BLOCKED
    if status in {"CUTOVER_COMPLETE", "ALREADY_INSTANCE", "CUTOVER_ROLLED_BACK"}:
        try:
            restarted = _start_services(home, stopped, mcp_url, ctrl)
        except Exception as exc:
            remaining = [svc for svc in stopped if svc.id not in getattr(exc, "started", [])]
            return _fail_recovery(home, "RESTART_FAILED", backup, str(exc), json_output=json_output,
                                  exit_code=EXIT_UNKNOWN, services=remaining or stopped, rollback=False)
        clear_sentinel(home)
        ok = status != "CUTOVER_ROLLED_BACK"
        cmd = ""
        payload = {"status": status, "home": str(home), "backup": backup, "restarted": restarted,
                   "rollback_command": cmd, **({"caution": ROLLBACK_CAUTION} if ok else {"error": detail})}
        lines = [f"cutover: {status}" if ok else f"cutover: rolled back ({detail})", f"  restarted: {', '.join(restarted) or '(none)'}"]
        if backup:
            lines.append(f"  backup: {backup}")
        if cmd:
            lines.append(f"  rollback: {cmd}")
        if ok:
            lines += [SESSION_RESTART_NOTE, ROLLBACK_CAUTION]
        _emit(payload, lines, json_output=json_output, err=not ok)
        return EXIT_READY if ok else EXIT_BLOCKED
    return _fail_recovery(home, "CUTOVER_RECOVERY_REQUIRED", backup, detail or status,
                          json_output=json_output, exit_code=EXIT_BLOCKED if status == "CUTOVER_RECOVERY_REQUIRED" else EXIT_UNKNOWN,
                          services=stopped)


def cmd_rollback(home: Path, backup: Path, *, json_output: bool = False, controller: Any = None,
                 cli_runner=_default_cli_runner, _locked: bool = False) -> int:
    lock = home / WRAPPER_LOCK_REL
    if not _locked and (lock.exists() or lock.is_symlink()):
        return _exclusive_wrapper(home, lambda: cmd_rollback(home, backup, json_output=json_output,
            controller=controller, cli_runner=cli_runner, _locked=True), json_output=json_output)
    ctrl, resolved, mcp_url = controller or SystemServiceController(), backup.expanduser().absolute(), _mcp_url_for(home, None)
    # A selected rollback must be a direct, unaliased record of this installation.
    selected = _verified_backup_snapshot(home)
    if (selected is None or resolved not in selected
            or any(path != resolved and item["phase"] == "publishing"
                   for path, item in selected.items())):
        _emit({"status": "BLOCKED", "reason": "CUTOVER_BACKUP_NOT_SELECTED",
               "home": str(home), "backup": str(resolved)},
              ["rollback: blocked (CUTOVER_BACKUP_NOT_SELECTED)"], json_output=json_output, err=True)
        return EXIT_BLOCKED
    services = ordered_for_stop(ctrl.list_services(home, None))
    if cli_runner is _default_cli_runner:
        blocker = _payload_blocker(home)
        if blocker:
            _emit({"status": "BLOCKED", "reason": "CUTOVER_SOURCE_REQUIRED", "home": str(home), "error": blocker},
                  ["rollback: blocked (CUTOVER_SOURCE_REQUIRED)", f"  {blocker}"], json_output=json_output, err=True)
            return EXIT_BLOCKED
    blocker = _service_blocker(home, services)
    if blocker:
        _emit({"status": "BLOCKED", "reason": "CUTOVER_SERVICE_UNSUPPORTED", "home": str(home), "error": blocker},
              ["rollback: blocked (CUTOVER_SERVICE_UNSUPPORTED)", f"  {blocker}"], json_output=json_output, err=True)
        return EXIT_BLOCKED
    if not _locked:
        return _exclusive_wrapper(home, lambda: cmd_rollback(home, backup, json_output=json_output,
            controller=controller, cli_runner=cli_runner, _locked=True), json_output=json_output)
    # A prior maintenance marker is evidence of an incomplete operation, not
    # permission to replace it with a rollback of an arbitrary older backup.
    marker_path = home / SENTINEL_REL
    if marker_path.exists() or marker_path.is_symlink():
        marker = _read_json_safe(marker_path)
        if (marker is None or marker.get("active") is not True
                or marker.get("phase") not in ("cutover", "rollback", "recovery_required")
                or marker.get("backup") not in (None, "", str(resolved))
                or selected[resolved]["phase"] != "publishing"):
            return _lock_blocked(home, "CUTOVER_MAINTENANCE_PRESENT", json_output=json_output)
    write_sentinel(home, "rollback", backup=str(resolved))
    try:
        for svc in services:
            ctrl.stop_service(home, svc)
    except Exception as exc:
        return _fail_recovery(home, "ROLLBACK_STOP_FAILED", str(resolved), str(exc), json_output=json_output, exit_code=EXIT_BLOCKED)
    before = _verified_backup_snapshot(home)
    if before != selected:
        return _fail_recovery(home, "ROLLBACK_BACKUP_CHANGED", str(resolved),
                              "backup records changed while stopping services",
                              json_output=json_output, exit_code=EXIT_UNKNOWN)
    proc = _run_scope(home, ["rollback", "--home", str(home), "--writers-stopped", "--backup", str(resolved)], cli_runner)
    out, err = proc.stdout.strip(), proc.stderr.strip()
    after = _verified_backup_snapshot(home)
    original = before[resolved]
    expected = {**before, resolved: {**original, "phase": "rolled-back"}}
    terminal_ok = (proc.returncode == 0 and not err and after == expected
                   and ((out == "CUTOVER_ROLLED_BACK" and original["phase"] != "rolled-back")
                        or (out == "ALREADY_ROLLED_BACK" and original["phase"] == "rolled-back")))
    if not terminal_ok:
        detail = err or out or f"exit {proc.returncode}"
        # Only an explicit pre-publication refusal plus unchanged records permits restart.
        if (proc.returncode == EXIT_BLOCKED and not out
                and err == "CUTOVER_SOURCE_CHANGED"
                and original["phase"] == "committed" and after == before):
            try:
                restarted = _start_services(home, services, mcp_url, ctrl)
            except Exception as exc:
                remaining = [svc for svc in services if svc.id not in getattr(exc, "started", [])]
                return _fail_recovery(home, "ROLLBACK_STOP_RESTART_FAILED", str(resolved), str(exc),
                                      json_output=json_output, exit_code=EXIT_UNKNOWN,
                                      services=remaining or services, rollback=False)
            clear_sentinel(home)
            _emit({"status": "BLOCKED", "reason": "CUTOVER_ROLLBACK_BLOCKED", "home": str(home),
                   "backup": str(resolved), "detail": detail, "restarted": restarted},
                  ["cutover: rollback blocked (CUTOVER_ROLLBACK_BLOCKED)",
                   f"  rollback refused before writing: {detail}",
                   f"  restarted: {', '.join(restarted) or '(none)'}",
                   "  no files were restored; the cutover is still in place."],
                  json_output=json_output, err=True)
            return EXIT_BLOCKED
        return _fail_recovery(home, "ROLLBACK_FAILED", str(resolved), detail,
                              json_output=json_output, exit_code=proc.returncode or EXIT_UNKNOWN)
    try:
        restarted = _start_services(home, services, mcp_url, ctrl)
    except Exception as exc:
        remaining = [svc for svc in services if svc.id not in getattr(exc, "started", [])]
        return _fail_recovery(home, "ROLLBACK_RESTART_FAILED", str(resolved), str(exc), json_output=json_output,
                              exit_code=EXIT_UNKNOWN, services=remaining or services, rollback=False)
    clear_sentinel(home)
    _emit({"status": out, "home": str(home), "backup": str(resolved), "restarted": restarted},
          [f"rollback: {out}", f"  backup: {resolved}", f"  restarted: {', '.join(restarted) or '(none)'}"], json_output=json_output)
    return EXIT_READY


def main(argv: list[str] | None = None, *, controller: Any = None, cli_runner=_default_cli_runner) -> int:
    os.umask(0o077)
    default_home = os.environ.get("AGENTSTACK_HOME") or str(Path.home() / ".agentstack")
    parser = argparse.ArgumentParser(prog="agentstack-cutover", description="Orchestrate scope cutover and rollback.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("preflight", "run strict cutover preflight"), ("run", "run orchestrated scope cutover"), ("rollback", "roll back from a verified backup")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--home", default=default_home)
        p.add_argument("--json", action="store_true")
        if name == "run":
            p.add_argument("--canonical-project-id", type=int)
            p.add_argument("--dry-run", action="store_true")
        elif name == "rollback":
            p.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser().resolve()
    if args.command == "preflight":
        return cmd_preflight(home, json_output=args.json, cli_runner=cli_runner)
    if args.command == "run":
        return cmd_run(home, canonical_project_id=args.canonical_project_id, dry_run=args.dry_run, json_output=args.json, controller=controller, cli_runner=cli_runner)
    return cmd_rollback(home, args.backup, json_output=args.json, controller=controller, cli_runner=cli_runner)


if __name__ == "__main__":
    raise SystemExit(main())
