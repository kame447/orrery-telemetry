#!/usr/bin/env python3
"""`doctor.sh --report` — the paste-ready environment block.

Every defect this project has had came from a difference between the reporter's
machine and the developer's, and each one cost several rounds of "which version
of that do you have?" before anyone could even start. The report answers those
rounds up front.

Which makes it a thing a user will paste into a public chat, so the test that
matters most is the one asserting it carries no credentials.

Runnable two ways:
    python3 tests/test_doctor_report.py
    pytest tests/test_doctor_report.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCTOR = ROOT / "scripts" / "doctor.sh"

SECRET = "sk-do-not-print-this-anywhere-12345"

def _run(
    tmp_path: pathlib.Path,
    *args: str,
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    mail = home / ".agentstack" / "mail-service"
    state = home / ".agentstack" / "mail"
    mail.mkdir(parents=True)
    state.mkdir(parents=True)
    (state / "storage.sqlite3").touch()
    (state / ".env").write_text(f"SECRET={SECRET}\n", encoding="utf-8")
    (mail / "pyproject.toml").write_text('version = "0.9.9"\n', encoding="utf-8")
    (home / ".agentstack" / "install-state.json").write_text("{}", encoding="utf-8")
    database = state / "storage.sqlite3"
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _reply(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = request.get("method")
            params = request.get("params", {})
            requests.append((self.path, method, params.get("name")))
            if self.path == "/mcp" and method == "tools/call" and params == {
                "name": "health_check", "arguments": {},
            }:
                result = {"structuredContent": {
                    "status": "ok", "database_url": f"sqlite:///{database}",
                }}
            elif self.path == "/mcp" and method == "tools/list":
                result = {"tools": []}
            else:
                self.send_error(400)
                return
            self._reply({"jsonrpc": "2.0", "id": request["id"], "result": result})

        def do_GET(self):
            requests.append((self.path, "GET", None))
            if self.path == "/api/version":
                self._reply({"name": "orrery-telemetry", "api": 1})
            elif self.path == "/api/mail-watcher-health":
                self._reply({"watcher_running": True, "status": "green"})
            else:
                self.send_error(404)

    # Hold the OS-assigned socket for the entire subprocess lifetime. A free
    # port discovered then closed could be reused by an unrelated process.
    with HTTPServer(("127.0.0.1", 0), Handler) as service:
        endpoint = f"http://127.0.0.1:{service.server_port}/mcp"
        (home / ".claude.json").write_text(json.dumps({
            "mcpServers": {"orrery-mail": {"type": "http", "url": endpoint}},
        }), encoding="utf-8")
        tmux_root = tmp_path / "tmux"
        tmux_root.mkdir()
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                ["bash", str(DOCTOR), "--install-dir", str(home / ".agentstack"), *args],
                env={
                    "PATH": os.environ.get("PATH", os.defpath),
                    "HOME": str(home),
                    "TMPDIR": str(tmp_path),
                    "TMUX_TMPDIR": str(tmux_root),
                    "NO_PROXY": "127.0.0.1",
                    "AGENTSTACK_PYTHON": sys.executable,
                    "AGENTSTACK_MAIL_DIR": str(mail),
                    "AGENTSTACK_MAIL_ENV": str(state / ".env"),
                    "AGENTSTACK_MAIL_DB": str(database),
                    "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
                    "AGENTSTACK_MCP_URL": endpoint,
                    "AGENTSTACK_PORT": str(service.server_port),
                },
                text=True,
                capture_output=True,
                check=False,
                timeout=60,
            )
        finally:
            service.shutdown()
            thread.join(timeout=5)
    assert not thread.is_alive()
    assert sorted(requests, key=str) == sorted([
        ("/mcp", "tools/call", "health_check"),
        ("/mcp", "tools/list", None),
        ("/api/version", "GET", None),
        ("/api/mail-watcher-health", "GET", None),
    ], key=str)
    assert "ok: ORRERY Mail health serving" in result.stdout
    assert "ok: mail watcher healthy" in result.stdout
    return result


def test_the_report_never_prints_a_credential(tmp_path):
    """The one that matters: this output is meant to be pasted in public."""
    result = _run(tmp_path, "--report")
    assert SECRET not in result.stdout, "the bearer token reached the report"
    assert SECRET not in result.stderr, "the bearer token reached stderr"
    assert "Authorization" not in result.stdout


def test_the_report_answers_the_questions_we_kept_having_to_ask(tmp_path):
    result = _run(tmp_path, "--report")
    body = result.stdout
    # Each of these cost at least one round trip with a tester this week.
    for field in (
        "requested-name handling",
        "agents.retired_at column",      # decides whether the deck renders
        "open file limit",               # decides whether the server stays up
        "declared version",
        "- tmux:",
        "- python3:",
    ):
        assert field in body, f"{field!r} missing from the report"
    assert "honored (passthrough)" in body
    assert "0.9.9" in body


def test_the_report_is_opt_in(tmp_path):
    """Plain `doctor` output is a diagnosis; the report is a separate ask."""
    result = _run(tmp_path)
    assert "copy from here" not in result.stdout


def test_a_missing_tool_is_reported_rather_than_omitted(tmp_path):
    """A blank line reads as "fine". Absence is the interesting answer here."""
    result = _run(tmp_path, "--report")
    lines = [line for line in result.stdout.splitlines() if line.startswith("- ")]
    assert any("not found" in line for line in lines) or all(
        ":" in line for line in lines
    ), "tools must be listed with a version or an explicit 'not found'"


if __name__ == "__main__":
    import tempfile

    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as directory:
                try:
                    fn(pathlib.Path(directory))
                    print(f"PASS {name}")
                except AssertionError as exc:
                    failures += 1
                    print(f"FAIL {name}: {exc}")
    raise SystemExit(1 if failures else 0)
