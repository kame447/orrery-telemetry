"""Private Linux token issuer and fixed-target, loopback-only inference gateway."""

import argparse
from contextlib import ExitStack
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import stat
import struct
import sys
import threading
import time


class Tickets:
    """Stateless, boot-local capabilities. Restart invalidates every ticket."""

    def __init__(self, ttl):
        if not 1 <= ttl <= 3600:
            raise ValueError("invalid lifetime")
        self.ttl = ttl
        self._key = secrets.token_bytes(32)

    def _sign(self, payload):
        return hmac.new(self._key, payload, hashlib.sha256).digest()[:16]

    def issue(self):
        payload = struct.pack("!Q", int(time.monotonic()) + self.ttl) + secrets.token_bytes(8)
        return (payload + self._sign(payload)).hex()

    def valid(self, token):
        if not re.fullmatch("[0-9a-f]{64}", token):
            return False
        raw = bytes.fromhex(token)
        return (hmac.compare_digest(raw[16:], self._sign(raw[:16]))
                and time.monotonic() < struct.unpack("!Q", raw[:8])[0])


class Issuer(socketserver.StreamRequestHandler):
    timeout = 2

    def handle(self):
        peer = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", peer)[1] != os.geteuid():
            return
        if self.rfile.readline(256) == self.server.expected:
            self.wfile.write(self.server.tickets.issue().encode("ascii") + b"\n")


class LifecycleController(socketserver.StreamRequestHandler):
    """Operator control stays on same-user IPC, separate from inference tickets."""
    timeout = 3

    def handle(self):
        peer = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", peer)[1] != os.geteuid():
            return
        raw = self.rfile.readline(4097)
        try:
            if len(raw) > 4096 or not raw.endswith(b"\n"):
                raise ValueError()
            document = json.loads(raw)
            status, body = self.server.manager.control(document)
        except (ValueError, UnicodeError, RecursionError):
            status, body = 400, {"error": "Invalid lifecycle request."}
        except self.server.manager.error_type as exc:
            status, body = exc.status, {"error": str(exc)}
        except OSError:
            status, body = 503, {"error": "The local model settings could not be updated."}
        self.wfile.write(json.dumps({"status": status, "body": body}).encode() + b"\n")


def _net_input(total, usage):
    # Only Seppia 0.6.4 reports an inclusive prompt count here. Never infer
    # this from the magnitudes: valid Anthropic net counts can exceed cache too.
    cached = usage.get("cache_read_input_tokens")
    if (type(total) is int and type(cached) is int and 0 < cached <= total
            and "cache_creation_input_tokens" not in usage):
        return total - cached
    return None


def _seppia_messages(response, mime):
    """Adapt only the opted-in 0.6.4 Messages wire format; never buffer a stream."""
    if mime == "application/json":
        limit = 8 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) <= limit:
            try:
                obj = json.loads(raw)
                usage = obj["usage"]
                net = _net_input(usage["input_tokens"], usage)
                if obj.get("type") == "message" and net is not None:
                    usage["input_tokens"] = net
                    raw = json.dumps(obj, allow_nan=False).encode()
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        yield raw
        return

    # Seppia emits a single JSON data line per event. The start count is
    # provisional: reused_tokens() is only available in the final delta.
    # dsh's updateUsage overwrites each reported field, so settle *both*
    # input fields together without delaying content or hiding cache hits.
    total = None
    limit = 1024 * 1024
    while line := response.readline(limit + 1):
        if len(line) > limit:
            yield line
            return  # Caller streams the remainder verbatim.
        if line.startswith(b"data:") and b'"usage"' in line:
            try:
                event = json.loads(line[5:])
                if event["type"] == "message_start":
                    total = None
                    usage = event["message"]["usage"]
                    if "cache_read_input_tokens" not in usage:
                        total = usage["input_tokens"]
                elif event["type"] == "message_delta":
                    usage = event["usage"]
                    if isinstance(usage, dict) and "input_tokens" not in usage:
                        net = _net_input(total, usage)
                        if net is not None:
                            usage["input_tokens"] = net
                            ending = line[len(line.rstrip(b"\r\n")):]
                            line = b"data: " + json.dumps(event, allow_nan=False).encode() + ending
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        yield line


class Gateway(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        # Never log request targets, headers, prompts, or model output.
        pass

    def send_error(self, code, *args, **kwargs):
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.forward("GET", "/v1/models")

    def do_POST(self):
        self.forward("POST", "/v1/messages" if self.path == "/v1/messages" else "/v1/chat/completions")

    def forward(self, method, path):
        lifecycle = getattr(self.server, "lifecycle", None)
        auth = self.headers.get_all("Authorization", [])
        keys = self.headers.get_all("x-api-key", [])
        headers = {"Content-Type": "application/json"}
        if path == "/v1/messages":
            if auth or len(keys) != 1 or not self.server.tickets.valid(keys[0]):
                return self.send_error(401)
            versions = self.headers.get_all("anthropic-version", [])
            if versions and versions != ["2023-06-01"]:
                return self.send_error(400)
            headers["anthropic-version"] = "2023-06-01"
        elif (keys or len(auth) != 1 or not auth[0].startswith("Bearer ")
              or not self.server.tickets.valid(auth[0][7:])):
            return self.send_error(401)
        if self.path != path or self.headers.get_all("Host") != [self.server.authority]:
            return self.send_error(403)
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) > 1:
            return self.send_error(400)
        body = None
        if method == "POST":
            if (not lengths or not re.fullmatch("[0-9]{1,8}", lengths[0])
                    or not 0 < int(lengths[0]) <= 8 * 1024 * 1024):
                return self.send_error(413)
            body = self.rfile.read(int(lengths[0]))
            try:
                data = json.loads(body.decode("utf-8"))
                allowed = lifecycle.models if lifecycle is not None else {self.server.model}
                if not isinstance(data, dict) or not isinstance(data.get("model"), str) or data["model"] not in allowed:
                    return self.send_error(403)
                if data.get("stream") is True:
                    headers["Accept"] = "text/event-stream"
                # Normalize duplicate keys before passing the checked request upstream.
                body = json.dumps(data, allow_nan=False).encode("utf-8")
            except (ValueError, RecursionError):
                return self.send_error(400)
        elif lengths and lengths != ["0"]:
            return self.send_error(400)

        if lifecycle is not None:
            if method == "GET":
                payload = json.dumps(lifecycle.catalog()).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            try:
                with lifecycle.request(data["model"]) as port:
                    return self.forward_upstream(method, path, body, headers, port)
            except lifecycle.error_type as exc:
                payload = json.dumps({"type": "error", "error": {
                    "type": "service_unavailable", "message": str(exc)}}).encode()
                self.send_response(exc.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
        return self.forward_upstream(method, path, body, headers, self.server.upstream)

    def forward_upstream(self, method, path, body, headers, port):
        # HTTPConnection does not use ambient proxy settings or follow redirects.
        upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
        try:
            upstream.request(method, path, body, headers)
            response = upstream.getresponse()
            if response.status != 200:
                upstream.close()
                return self.send_error(502)
            if method == "GET":
                payload = response.read(1024 * 1024 + 1)
                if len(payload) > 1024 * 1024:
                    return self.send_error(502)
                data = json.loads(payload)
                models = [m for m in data["data"] if isinstance(m, dict)
                          and m.get("id") == self.server.model]
                if not models:
                    return self.send_error(503)
                payload = json.dumps({"object": "list", "data": models}).encode()
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, RecursionError):
            upstream.close()
            return self.send_error(502)
        finally:
            if method == "GET":
                upstream.close()
        try:
            self.send_response(200)
            mime = response.headers.get_content_type()
            self.send_header("Content-Type", "text/event-stream" if
                             method == "POST" and mime == "text/event-stream" else "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            if method == "GET":
                self.wfile.write(payload)
            else:
                if (path == "/v1/messages" and getattr(self.server, "seppia_compat", None) == "0.6.4"
                        and mime in ("application/json", "text/event-stream")):
                    for chunk in _seppia_messages(response, mime):
                        self.wfile.write(chunk)
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
        finally:
            upstream.close()


class LimitedThreads(socketserver.ThreadingMixIn):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Exceptions from parsers may contain sensitive data.
        pass


class TokenServer(LimitedThreads, socketserver.UnixStreamServer):
    pass


class ProxyServer(LimitedThreads, HTTPServer):
    pass


def private_dir(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PermissionError("unsafe runtime directory")


def lifecycle_module():
    # The production service uses python -I. Resolve only the packaged sibling,
    # rather than adding a writable working directory or PYTHONPATH to imports.
    name = "orrery_local_inference_manager"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("local_inference_manager.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--listen-port", required=True, type=int)
    parser.add_argument("--upstream-port", required=True, type=int)
    parser.add_argument("--ttl-seconds", type=int, default=3600)
    parser.add_argument("--seppia-compat", choices=["0.6.4"],
                        help="Adapt Messages usage for Seppia 0.6.4 only; unset when upgrading")
    parser.add_argument("--lifecycle-config", type=Path,
                        help="Private, explicit registrations for on-demand local models")
    args = parser.parse_args()
    if (not hasattr(socket, "SO_PEERCRED") or not args.model
            or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", args.profile)
            or args.listen_port == args.upstream_port
            or not all(1 <= p <= 65535 for p in (args.listen_port, args.upstream_port))):
        parser.error("invalid local inference configuration")
    os.umask(0o177)
    runtime = Path("/run/user") / str(os.geteuid())
    private_dir(runtime)
    directory = runtime / "orrery-local-inference"
    private_dir(directory)
    path = directory / (args.profile + ".sock")
    tickets = Tickets(args.ttl_seconds)
    manager = None
    if args.lifecycle_config is not None:
        try:
            manager = lifecycle_module().Manager.from_config(args.lifecycle_config)
            if (args.model not in manager.models
                    or manager.models[args.model].upstream_port != args.upstream_port
                    or any(m.upstream_port == args.listen_port for m in manager.models.values())):
                raise ValueError()
        except (OSError, ValueError, lifecycle_module().LifecycleError):
            parser.error("invalid or unavailable local inference lifecycle configuration")
    with ProxyServer(("127.0.0.1", args.listen_port), Gateway) as proxy:
        proxy.tickets = tickets
        proxy.authority = f"127.0.0.1:{args.listen_port}"
        proxy.upstream = args.upstream_port
        proxy.model = args.model
        proxy.seppia_compat = args.seppia_compat
        proxy.lifecycle = manager
        # RuntimeDirectory= is managed by the service. Never unlink a pre-existing socket.
        with ExitStack() as stack:
            server = stack.enter_context(TokenServer(str(path), Issuer))
            server.expected = f"ISSUE {args.profile} http://{proxy.authority}/v1\n".encode()
            server.tickets = tickets
            if manager is not None:
                control = stack.enter_context(TokenServer(str(directory / "lifecycle.sock"), LifecycleController))
                control.manager = manager
                threading.Thread(target=control.serve_forever, daemon=True).start()
                threading.Thread(target=manager.loop, daemon=True).start()
                stack.callback(manager.close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            proxy.serve_forever()


if __name__ == "__main__":
    main()
