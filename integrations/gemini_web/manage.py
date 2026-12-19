#!/usr/bin/env python3
"""Install the optional Gemini Web MCP and open its dedicated local browser."""
from __future__ import annotations

import argparse
import copy
from contextlib import contextmanager
import fcntl
import http.client
import json
import os
from pathlib import Path
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from urllib.parse import urlparse
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
NAME = "gemini-web"
DEFAULT_TARGET = Path.home() / ".agentstack/integrations/gemini_web"
DEFAULT_DATA = Path.home() / ".agentstack/gemini-web"


class SetupError(RuntimeError):
    pass


def read_regular(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise SetupError(f"Refusing non-regular configuration file: {path}")
    return path.read_bytes()


def plan_claude(raw: bytes | None, command: str) -> bytes:
    value = json.loads(raw or b"{}")
    if not isinstance(value, dict):
        raise SetupError("Claude configuration must be a JSON object.")
    current = value.get("mcpServers", {})
    if not isinstance(current, dict):
        raise SetupError("Claude mcpServers must be an object.")
    desired = {"type": "stdio", "command": command, "args": []}
    if NAME in current:
        if current[NAME] == desired:
            return raw
        raise SetupError("Claude already has a different gemini-web entry; refusing to replace it.")
    updated = copy.deepcopy(value)
    updated.setdefault("mcpServers", {})[NAME] = desired
    return (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode()


def plan_codex(raw: bytes | None, command: str) -> bytes:
    text = (raw or b"").decode()
    value = tomllib.loads(text)
    current = value.get("mcp_servers", {})
    if not isinstance(current, dict):
        raise SetupError("Codex mcp_servers must be a table.")
    desired = {"command": command, "args": [], "startup_timeout_sec": 20, "tool_timeout_sec": 270}
    if NAME in current:
        if current[NAME] == desired:
            return raw
        raise SetupError("Codex already has a different gemini-web entry; refusing to replace it.")
    addition = (
        "\n[mcp_servers.gemini-web]\n"
        f"command = {json.dumps(command, ensure_ascii=False)}\n"
        "args = []\nstartup_timeout_sec = 20\ntool_timeout_sec = 270\n"
    )
    result = text.rstrip("\n") + "\n" + addition
    parsed = tomllib.loads(result)
    expected = copy.deepcopy(value)
    expected.setdefault("mcp_servers", {})[NAME] = desired
    if parsed != expected:
        raise SetupError("Codex configuration did not round-trip; no change was written.")
    return result.encode()


def atomic_write(path: Path, content: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def private_dir(path: Path) -> None:
    if path.is_symlink():
        raise SetupError(f"Refusing symlinked private directory: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def executable(value: str | None, fallback: str) -> str:
    found = value or shutil.which(fallback)
    if not found or not Path(found).is_file() or not os.access(found, os.X_OK):
        raise SetupError(f"Executable is unavailable: {value or fallback}")
    return str(Path(found).resolve())


def browser_executable(value: str | None) -> str:
    candidates = [value] if value else [
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"), shutil.which("chromium"),
    ]
    for item in candidates:
        if item and Path(item).is_file() and os.access(item, os.X_OK):
            return str(Path(item).absolute())
    raise SetupError("A Chromium browser is required. Pass --browser with its executable path.")


def install(args: argparse.Namespace) -> None:
    target, data = args.target.expanduser().absolute(), args.data_dir.expanduser().absolute()
    command = str(target / "run.sh")
    configs = [(args.claude_config.expanduser(), plan_claude),
               (args.codex_config.expanduser(), plan_codex)]
    plans = [(path, read_regular(path), planner) for path, planner in configs]
    planned = [(path, original, planner(original, command)) for path, original, planner in plans]
    runtime = {"version": 1, "python": sys.executable, "node": executable(args.node, "node"),
               "browser": browser_executable(args.browser), "data_dir": str(data)}
    npm = executable(args.npm, "npm")
    node_version = subprocess.check_output([runtime["node"], "-p", "process.versions.node"], text=True).strip()
    if int(node_version.split(".")[0]) < 22:
        raise SetupError("Node.js 22 or newer is required; the system installation was not changed.")
    if target.exists():
        raise SetupError(f"Installation already exists: {target}. It was not overwritten.")
    print(json.dumps({"target": str(target), "data_dir": str(data),
                      "mcp_name": NAME, "configs": [str(p) for p, _, _ in planned],
                      "browser": runtime["browser"], "node_version": node_version}, ensure_ascii=False))
    if args.dry_run:
        return
    private_dir(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".gemini-web-install-", dir=target.parent))
    published = False
    try:
        for name in ["package.json", "package-lock.json", "run.sh", "manage.py", "README.md"]:
            shutil.copy2(HERE / name, staged / name)
        shutil.copytree(HERE / "src", staged / "src")
        atomic_write(staged / "runtime.json", (json.dumps(runtime, indent=2) + "\n").encode())
        launcher = ("#!/bin/bash\nset -euo pipefail\n"
                    'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
                    'if [[ "$#" == 0 ]]; then set -- serve; fi\n'
                    f'exec {shlex.quote(sys.executable)} "$SCRIPT_DIR/manage.py" "$@"\n')
        atomic_write(staged / "run.sh", launcher.encode(), mode=0o755)
        atomic_write(staged / "open-browser.command", (
            '#!/bin/bash\nset -euo pipefail\n'
            'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'exec "$SCRIPT_DIR/run.sh" browser\n').encode(), mode=0o755)
        env = dict(os.environ)
        env["PATH"] = str(Path(runtime["node"]).parent) + os.pathsep + env.get("PATH", "")
        subprocess.run([npm, "ci", "--ignore-scripts", "--omit=dev", "--no-audit", "--no-fund"],
                       cwd=staged, env=env, check=True)
        for path, original, _ in planned:
            if read_regular(path) != original:
                raise SetupError(f"Configuration changed during installation: {path}; no config was overwritten.")
        backup = data / "backups" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        private_dir(backup)
        for index, (path, original, _) in enumerate(planned):
            if original is not None:
                atomic_write(backup / f"{index}-{path.name}", original)
        os.rename(staged, target)
        published = True
        changed = []
        try:
            for path, original, result in planned:
                if read_regular(path) != original:
                    raise SetupError(f"Configuration changed before writing: {path}")
                if original != result:
                    atomic_write(path, result)
                    changed.append((path, original, result))
        except Exception:
            rolled_back = True
            for path, original, result in reversed(changed):
                if read_regular(path) == result:
                    if original is None:
                        path.unlink()
                    else:
                        atomic_write(path, original)
                else:
                    rolled_back = False
            if rolled_back and all(read_regular(path) == original for path, original, _ in planned):
                shutil.rmtree(target)
            raise
        atomic_write(data / "installation.json", (json.dumps({
            "target": str(target), "configs": [str(p) for p, _, _ in planned],
            "backup_dir": str(backup), "installed_at": datetime.now(timezone.utc).isoformat(),
        }, indent=2) + "\n").encode())
        print("Installed gemini-web for Claude and Codex. Existing tool approvals are unchanged.")
        print(f"Open the dedicated browser: {shlex.quote(str(target / 'run.sh'))} browser")
    finally:
        if not published and staged.exists():
            shutil.rmtree(staged)


def runtime_config() -> dict:
    raw = read_regular(HERE / "runtime.json")
    if raw is None:
        raise SetupError("Not installed. Run manage.py install first.")
    value = json.loads(raw)
    if value.get("version") != 1:
        raise SetupError("Unsupported runtime configuration.")
    return value


def active_port(profile: Path) -> int | None:
    raw = read_regular(profile / "DevToolsActivePort")
    if raw is None:
        return None
    lines = raw.decode().splitlines()
    if (len(lines) < 2 or not lines[0].isascii() or not lines[0].isdigit()
            or not 1 <= int(lines[0]) <= 65535
            or not lines[1].startswith("/devtools/browser/")):
        raise SetupError("The browser's DevToolsActivePort file is malformed.")
    return int(lines[0])


def endpoint_ready(profile: Path) -> bool:
    port = active_port(profile)
    if port is None:
        return False
    expected_path = read_regular(profile / "DevToolsActivePort").decode().splitlines()[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/json/version")
        response = connection.getresponse()
        raw = response.read(65537)
        if response.status != 200 or len(raw) > 65536:
            return False
        value = json.loads(raw)
        url = urlparse(value.get("webSocketDebuggerUrl", ""))
        return (url.scheme == "ws" and url.hostname == "127.0.0.1"
                and url.port == port and url.path == expected_path
                and not url.username and not url.password)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


@contextmanager
def startup_lock(data: Path):
    private_dir(data)
    path = data / "browser-start.lock"
    if path.is_symlink():
        raise SetupError("Refusing a symlinked browser startup lock.")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SetupError("The dedicated browser is already being started.") from exc
        yield
    finally:
        os.close(fd)


def open_browser() -> None:
    cfg = runtime_config()
    data = Path(cfg["data_dir"])
    with startup_lock(data):
        _open_browser_locked(cfg, data)


def _open_browser_locked(cfg: dict, data: Path) -> None:
    profile = data / "profile"
    private_dir(profile)
    if endpoint_ready(profile):
        print("The dedicated Gemini browser is already running.")
        return
    pid_path = data / "browser.json"
    record = json.loads(read_regular(pid_path) or b"{}")
    pid = record.get("pid")
    if isinstance(pid, int) and pid > 0:
        result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
        if result.returncode == 0 and str(profile) in result.stdout:
            raise SetupError("The dedicated browser is running, but its connection is unavailable. No second launch was attempted.")
    port_path = profile / "DevToolsActivePort"
    if port_path.exists():
        if not isinstance(pid, int) or pid <= 0:
            raise SetupError("An unconfirmed browser profile exists. Its connection file was preserved; close that browser before recovery.")
        read_regular(port_path)
        port_path.unlink()
    log_path = data / "browser.log"
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as log:
        process = subprocess.Popen([
            cfg["browser"], f"--user-data-dir={profile}",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
            "--no-first-run", "--no-default-browser-check", "https://gemini.google.com/app",
        ], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    atomic_write(pid_path, (json.dumps({"pid": process.pid, "profile": str(profile)}) + "\n").encode())
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SetupError(f"The dedicated browser exited ({process.returncode}). See {log_path}")
        port = active_port(profile)
        if port and endpoint_ready(profile):
            print("Dedicated Gemini browser opened. Sign in normally in that window.")
            print(f"Loopback debugging endpoint: http://127.0.0.1:{port}")
            return
        time.sleep(0.2)
    raise SetupError(f"Browser startup was not confirmed. See {log_path}; no second launch was attempted.")


def serve() -> None:
    cfg = runtime_config()
    data = Path(cfg["data_dir"])
    env = dict(os.environ)
    env["ORRERY_GEMINI_WEB_STATE_DIR"] = str(data)
    env["ORRERY_GEMINI_WEB_CDP_FILE"] = str(data / "profile" / "DevToolsActivePort")
    os.execve(cfg["node"], [cfg["node"], str(HERE / "src/server.mjs")], env)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("install", help="Install and register this optional MCP in Claude and Codex.")
    setup.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    setup.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    setup.add_argument("--claude-config", type=Path, default=Path.home() / ".claude.json")
    setup.add_argument("--codex-config", type=Path, default=Path.home() / ".codex/config.toml")
    setup.add_argument("--node")
    setup.add_argument("--npm")
    setup.add_argument("--browser")
    setup.add_argument("--dry-run", action="store_true")
    sub.add_parser("browser", help="Open the dedicated browser for normal manual sign-in.")
    sub.add_parser("serve", help="Run the stdio MCP; the browser is connected lazily.")
    args = parser.parse_args()
    try:
        if args.action == "install":
            install(args)
        elif args.action == "browser":
            open_browser()
        else:
            serve()
        return 0
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"gemini-web: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
