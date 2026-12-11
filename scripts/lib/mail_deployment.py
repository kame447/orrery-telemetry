"""Resolve installer-owned Mail deployments and report inactive candidates."""

from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class DeploymentError(ValueError):
    pass


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DeploymentError("deployment-duplicate-key")
        result[key] = value
    return result


def regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def candidate_for_render(
    service_env: Path,
    service_root: Path,
    state_root: Path,
    mcp_url: str,
    *,
    historical: bool = False,
) -> Path:
    deployment = service_env.parent / "deployment.json"
    try:
        info = deployment.lstat()
    except FileNotFoundError:
        info = None
    except OSError as error:
        raise DeploymentError("deployment-unreadable") from error
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            raise DeploymentError("deployment-not-regular")
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise DeploymentError("deployment-permissions")
        try:
            value = json.loads(deployment.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise DeploymentError("deployment-unreadable") from error
        if not isinstance(value, dict) or value.get("kind") != "orrery-mail-deployment-v1":
            raise DeploymentError("deployment-kind")
        saved_state = value.get("state_root")
        saved_url = value.get("mcp_url")
        if value.get("service_env") != str(service_env):
            raise DeploymentError("deployment-mismatch")
        if historical:
            if not isinstance(saved_state, str) or not Path(saved_state).is_absolute() or not saved_url:
                raise DeploymentError("deployment-mismatch")
            if not isinstance(saved_url, str) or not saved_url.startswith(("http://", "https://")):
                raise DeploymentError("deployment-mismatch")
        elif saved_state != str(state_root) or saved_url != mcp_url:
            raise DeploymentError("deployment-mismatch")
        raw_venv = value.get("candidate_venv")
        source_id = value.get("source_id")
        if not isinstance(raw_venv, str) or not Path(raw_venv).is_absolute():
            raise DeploymentError("candidate-venv")
        if not isinstance(source_id, str) or not source_id:
            raise DeploymentError("source-id")
        candidate = Path(raw_venv).resolve()
        if value.get("enroll_bin") != str(candidate / "bin" / "agentstack-enroll"):
            raise DeploymentError("enroll-bin")
        return candidate

    # Pre-descriptor renders are identifiable only by exact recomputation at
    # the known endpoint and state root.
    candidates = service_root / "candidates"
    matches = []
    if candidates.is_dir():
        for source in candidates.iterdir():
            venv = (source / "venv").resolve()
            payload = "\0".join((source.name, str(venv), mcp_url, str(state_root))).encode()
            render_id = hashlib.sha256(payload).hexdigest()[:20]
            env = service_root / "renders" / f"{source.name}-{render_id}" / "service.env"
            if env.resolve() == service_env:
                matches.append(venv)
    if len(matches) != 1:
        raise DeploymentError("legacy-render-association")
    return matches[0]


def describe(path: Path) -> dict[str, str | int | None]:
    birth = getattr(path.lstat(), "st_birthtime", None)
    if birth is None and sys.platform.startswith("linux"):
        # Linux's Python stat_result omits birth time. GNU stat exposes it
        # when the underlying filesystem supplies it.
        result = subprocess.run(
            ["/usr/bin/stat", "-c", "%W", "--", str(path)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode == 0 and result.stdout.strip().isdigit():
            birth = int(result.stdout) or None

    def raise_walk_error(error: OSError) -> None:
        raise error

    size = 0
    for folder, _, names in os.walk(path, followlinks=False, onerror=raise_walk_error):
        for name in names:
            info = (Path(folder) / name).lstat()
            if stat.S_ISREG(info.st_mode):
                size += info.st_size
    return {
        "path": str(path),
        "apparent_bytes": size,
        "created_at": datetime.fromtimestamp(birth, timezone.utc).isoformat() if birth is not None else None,
    }


def managed_dirs(root: Path) -> list[Path]:
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise DeploymentError("managed-directory-unavailable")
    return [
        entry for entry in sorted(root.iterdir())
        if stat.S_ISDIR(entry.lstat().st_mode)
    ]


def candidate_binaries_ready(venv: Path, *, enrollment: bool) -> bool:
    names = ["agentstack-mail", "agentstack-mail-service", "agentstack-mail-migrate"]
    if enrollment:
        names.append("agentstack-enroll")
    binaries = [venv / "bin" / name for name in names]
    return all(path.is_file() and os.access(path, os.X_OK) for path in binaries)


def inventory(home: Path) -> dict[str, Any]:
    # Use the literal installed configuration reader. In particular, do not run
    # env.sh, runner scripts, or commands pointed to by those files.
    read_assignment = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "hooks" / "installed-env.py")
    )["read_assignment"]
    env_file = home / "env.sh"
    manifest = home / "install-state.json"
    if not regular(env_file) or not regular(manifest):
        raise DeploymentError("installed-metadata-unavailable")
    _, saved_root = read_assignment(env_file, "AGENTSTACK_MAIL_DIR")
    _, saved_env = read_assignment(env_file, "AGENTSTACK_MAIL_ENV")
    _, mcp_url = read_assignment(env_file, "AGENTSTACK_MCP_URL")

    def controller_setting(name: str) -> str:
        setting, value = read_assignment(env_file, name)
        return os.environ.get(name, "") if setting == "absent" else value

    root = Path(saved_root or home / "mail-service")
    installed = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    mail = installed.get("agent_mail") if isinstance(installed, dict) else None
    if (
        not isinstance(mail, dict)
        or mail.get("deployment_identified") is not True
        or not root.is_absolute()
        or not saved_env
        or not isinstance(mail.get("state_root"), str)
        or not Path(mail["state_root"]).is_absolute()
        or not mcp_url
    ):
        raise DeploymentError("active-reference-unconfirmed")

    root = root.resolve()
    state_root = Path(mail["state_root"]).resolve()
    venvs = {candidate / "venv" for candidate in managed_dirs(root / "candidates")}
    references = {}
    complete = set()
    renders_root = root / "renders"
    for render in managed_dirs(renders_root):
        service_env = render / "service.env"
        try:
            references[service_env] = candidate_for_render(service_env, root, state_root, mcp_url, historical=True)
        except DeploymentError as error:
            # An explicit render path or venv can be supplied at install time.
            # A name alone cannot narrow down a damaged render's association.
            raise DeploymentError("render-reference-unconfirmed") from error
        if regular(service_env) and regular(render / "run-agentstack-mail.sh"):
            complete.add(service_env)
    if any(render.is_symlink() for render in renders_root.iterdir()):
        raise DeploymentError("render-reference-unconfirmed")

    def referenced(env: object, reason: str, expected: object = None) -> Path:
        if not isinstance(env, str) or not Path(env).is_absolute() or Path(env) not in complete:
            raise DeploymentError(reason)
        service_env = Path(env)
        venv = references[service_env]
        if not candidate_binaries_ready(venv, enrollment=regular(service_env.with_name("deployment.json"))):
            raise DeploymentError(reason)
        if expected is not None and (
            not isinstance(expected, str) or not Path(expected).is_absolute() or Path(expected).resolve() != venv
        ):
            raise DeploymentError(reason)
        return venv

    current_venv = mail.get("candidate_venv")
    if not isinstance(current_venv, str):
        raise DeploymentError("active-reference-unconfirmed")
    active = {
        referenced(saved_env, "active-reference-unconfirmed"),
        referenced(mail.get("service_env"), "active-reference-unconfirmed", current_venv),
    }

    def runner_candidate(value: str) -> Path:
        runner = Path(value)
        if runner.name != "run-agentstack-mail.sh" or not runner.is_absolute():
            raise DeploymentError("runner-reference-unconfirmed")
        return referenced(str(runner.with_name("service.env")), "runner-reference-unconfirmed")

    # Follow mailctl's explicit PID file > configured runtime > default order.
    # The configured runner may differ from both the saved service env and the
    # PID file, for example when planning the next start.
    configured_runner = controller_setting("AGENTSTACK_MAIL_RUNNER")
    if configured_runner:
        active.add(runner_candidate(configured_runner))
    runtime = Path(controller_setting("AGENTSTACK_MAIL_RUNTIME_DIR") or root / "runtime")
    pidfile = Path(controller_setting("AGENTSTACK_MAIL_PIDFILE") or runtime / "agentstack-mail.pid")
    if not pidfile.is_absolute():
        raise DeploymentError("runner-reference-unconfirmed")
    # A stale marker can only protect extra candidates. Inspect neither the
    # process command line nor the endpoint.
    if pidfile.exists() or pidfile.is_symlink():
        if not regular(pidfile):
            raise DeploymentError("runner-reference-unconfirmed")
        with pidfile.open(encoding="utf-8") as stream:
            marker = stream.read(8193)
        lines = marker.splitlines()
        if len(marker) > 8192 or len(lines) != 2 or not re.fullmatch(r"[1-9][0-9]*(?:\s+.*)?", lines[0]):
            raise DeploymentError("runner-reference-unconfirmed")
        active.add(runner_candidate(lines[1]))

    rollback = set()
    if "update" in mail:
        update = mail["update"]
        if not isinstance(update, dict) or not isinstance(update.get("previous_candidate_venv"), str):
            raise DeploymentError("rollback-reference-unconfirmed")
        rollback.add(referenced(
            update.get("previous_service_env"), "rollback-reference-unconfirmed",
            update["previous_candidate_venv"],
        ))

    groups = []
    unknown = 0
    for venv in sorted(venvs - active - rollback):
        envs = [env for env, candidate in references.items() if candidate == venv]
        if (
            not envs or not venv.is_dir() or venv.is_symlink()
            or any(env not in complete for env in envs)
            or not candidate_binaries_ready(
                venv, enrollment=any(regular(env.with_name("deployment.json")) for env in envs)
            )
        ):
            unknown += 1
            continue
        groups.append({"venv": describe(venv), "renders": [describe(env.parent) for env in envs]})
    return {
        "status": "partial" if unknown else "complete",
        "protected": {
            "active": len(active & venvs),
            "rollback": len((rollback & venvs) - active),
            "unknown": unknown,
        },
        "rollback_recorded": bool(rollback),
        "groups": groups,
    }


def main() -> int:
    action, *args = sys.argv[1:]
    if action == "resolve":
        env, root, state_root, mcp_url = args
        try:
            print(candidate_for_render(
                Path(env).expanduser().resolve(), Path(root).expanduser().resolve(),
                Path(state_root).expanduser().resolve(), mcp_url,
            ))
        except DeploymentError as error:
            print(f"deployment metadata rejected: {error}", file=sys.stderr)
            return 1
    elif action == "list":
        try:
            result = inventory(Path(args[0]).expanduser().resolve())
        except DeploymentError as error:
            result = {"status": "protected", "reason": str(error), "groups": []}
        except (OSError, ValueError, RuntimeError):
            result = {"status": "protected", "reason": "inventory-unreadable", "groups": []}
        print(json.dumps(result, indent=2))
    else:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
