"""Exercise isolated local servers and ephemeral, synthetic credentials only."""

from contextlib import contextmanager
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "local_inference_broker.py"
spec = importlib.util.spec_from_file_location("local_inference_broker", SCRIPT)
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)


@contextmanager
def running(server):
    with server:
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(2)


class FakeModel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls += 1
        self.server.leaked = "Authorization" in self.headers or "Cookie" in self.headers
        self.send_response(self.server.status)
        if self.server.status == 302:
            self.send_header("Location", "/v1/models")
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"local"},{"id":"other"}]}')

    def do_POST(self):
        self.server.seen = (self.path, self.headers.get("anthropic-version"),
                            any(k in self.headers for k in ("authorization", "x-api-key", "cookie")))
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: test\n\ndata: [DONE]\n\n")


class BrokerTests(unittest.TestCase):
    def test_expiry_and_restart(self):
        with patch.object(broker.time, "monotonic", return_value=10):
            tickets = broker.Tickets(10)
            token = tickets.issue()
            self.assertTrue(tickets.valid(token))
            self.assertFalse(broker.Tickets(10).valid(token))
            self.assertFalse(tickets.valid("f" * 64))
        with patch.object(broker.time, "monotonic", return_value=20):
            self.assertFalse(tickets.valid(token))
        for lifetime in (0, 3601):
            with self.assertRaises(ValueError):
                broker.Tickets(lifetime)

    def test_private_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            broker.private_dir(directory)
            directory.chmod(0o750)
            with self.assertRaises(PermissionError):
                broker.private_dir(directory)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux peer credentials required")
    def test_issuer_binding(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = str(Path(tmp) / "local.sock")
            with running(broker.TokenServer(path, broker.Issuer)) as issuer:
                issuer.tickets = broker.Tickets(60)
                issuer.expected = b"ISSUE local http://127.0.0.1:8888/v1\n"

                def exchange(request):
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(2)
                        client.connect(path)
                        client.sendall(request)
                        client.shutdown(socket.SHUT_WR)
                        return client.recv(256)

                self.assertFalse(exchange(issuer.expected.replace(b"local", b"other")))
                self.assertFalse(exchange(issuer.expected.replace(b"8888", b"8889")))
                reply = exchange(issuer.expected)
                self.assertTrue(reply.endswith(b"\n") and len(reply) == 65)
                self.assertTrue(issuer.tickets.valid(reply[:-1].decode()))

    def test_proxy(self):
        with running(http.server.HTTPServer(("127.0.0.1", 0), FakeModel)) as model, \
                running(broker.ProxyServer(("127.0.0.1", 0), broker.Gateway)) as gateway:
            model.calls = 0
            model.status = 200
            gateway.tickets = broker.Tickets(60)
            gateway.model = "local"
            gateway.authority = f"127.0.0.1:{gateway.server_port}"
            gateway.upstream = model.server_port
            good = "Bearer " + gateway.tickets.issue()

            def call(auth=None, path="/v1/models", body=None, host=None, extra=None):
                headers = {"Cookie": "synthetic", **(extra or {})}
                if auth:
                    headers["Authorization"] = auth
                if host:
                    headers["Host"] = host
                conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=2)
                try:
                    conn.request("POST" if body else "GET", path, body, headers)
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()

            self.assertEqual(call()[0], 401)
            self.assertEqual(call("Bearer wrong")[0], 401)
            self.assertEqual(call(good, host="other")[0], 403)
            self.assertEqual(call(good, "/admin")[0], 403)
            chat = "/v1/chat/completions"
            self.assertEqual(call(good, chat, b'{"model":"other"}')[0], 403)
            self.assertEqual(call(good, chat, b'not-json')[0], 400)
            messages = "/v1/messages"
            body = b'{"model":"local","stream":true}'
            key = {"x-api-key": good[7:]}
            self.assertEqual(call(good, messages, body)[0], 401)
            self.assertEqual(call(good, messages, body, extra=key)[0], 401)
            self.assertEqual(call(good, chat, body, extra=key)[0], 401)
            self.assertEqual(call(None, messages, body, extra={**key, "X-API-KEY": "other"})[0], 401)
            self.assertEqual(call(None, messages, body, extra={**key, "anthropic-version": "bad"})[0], 400)
            self.assertEqual(call(None, messages, b'{"model":"other"}', extra=key)[0], 403)
            self.assertEqual(call(None, messages, body, extra=key),
                             (200, b"data: test\n\ndata: [DONE]\n\n"))
            self.assertEqual(model.seen, (messages, "2023-06-01", False))
            self.assertEqual(model.calls, 0)
            with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
                status, data = call(good)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data)["data"], [{"id": "local"}])
            self.assertFalse(model.leaked)
            model.status = 302
            self.assertEqual(call(good)[0], 502)
            self.assertEqual(model.calls, 2)
            self.assertEqual(call(good, chat, b'{"model":"local"}'),
                             (200, b"data: test\n\ndata: [DONE]\n\n"))


if __name__ == "__main__":
    unittest.main()
