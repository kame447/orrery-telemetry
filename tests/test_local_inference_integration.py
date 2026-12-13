"""Exercise the real Linux peer-credential exchange and a synthetic HTTP upstream."""
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HERE = Path(__file__).resolve().parent
fixtures = _load(HERE / "test_local_inference_broker.py")
client = _load(HERE.parent / "hooks" / "local_inference_credentials.py")
broker = fixtures.broker


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux peer credentials required")
class LocalIntegrationTests(unittest.TestCase):
    def test_private_issuer_to_loopback_and_stream(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            runtime = Path(tmp) / str(os.geteuid())
            runtime.mkdir(mode=0o700)
            directory = runtime / "orrery-local-inference"
            directory.mkdir(mode=0o700)
            path = directory / "local.sock"
            with (
                fixtures.running(http.server.HTTPServer(("127.0.0.1", 0), fixtures.FakeModel)) as model,
                fixtures.running(broker.ProxyServer(("127.0.0.1", 0), broker.Gateway)) as gateway,
                fixtures.running(broker.TokenServer(str(path), broker.Issuer)) as issuer,
            ):
                model.calls = 0
                model.status = 200
                gateway.tickets = issuer.tickets = broker.Tickets(60)
                gateway.model = "local"
                gateway.authority = f"127.0.0.1:{gateway.server_port}"
                gateway.upstream = model.server_port
                route = f"http://{gateway.authority}/v1"
                issuer.expected = f"ISSUE local {route}\n".encode("ascii")
                spec = {
                    "kind": "strata", "model_source": "server", "urls": [route],
                    "credential_ref": {"store": "local-inference", "connection": "local"},
                }
                # Redirect only the runtime root. OS ownership, modes, sockets and peer IDs are real.
                def runtime_path(base):
                    self.assertEqual(base, "/run/user")
                    return Path(tmp)

                with patch.object(client, "Path", runtime_path):
                    path.chmod(0o660)
                    with self.assertRaisesRegex(ValueError, "credential_unavailable"):
                        client.read_local("local", spec)
                    path.chmod(0o600)
                    token = client.read_local("local", spec)

                def request(method, endpoint, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
                    try:
                        headers = ({"x-api-key": token} if endpoint == "/v1/messages"
                                   else {"Authorization": "Bearer " + token})
                        conn.request(method, endpoint, body, headers)
                        response = conn.getresponse()
                        return response.status, response.read()
                    finally:
                        conn.close()

                status, data = request("GET", "/v1/models")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(data)["data"], [{"id": "local"}])
                self.assertFalse(model.leaked)
                self.assertEqual(request("POST", "/v1/chat/completions", b'{"model":"local"}'),
                                 (200, b"data: test\n\ndata: [DONE]\n\n"))
                self.assertEqual(request("POST", "/v1/messages", b'{"model":"local","stream":true}'),
                                 (200, b"data: test\n\ndata: [DONE]\n\n"))
                self.assertEqual(model.seen, ("/v1/messages", "2023-06-01", False))
                gateway.tickets = broker.Tickets(60)
                self.assertEqual(request("GET", "/v1/models")[0], 401)


if __name__ == "__main__":
    unittest.main()
