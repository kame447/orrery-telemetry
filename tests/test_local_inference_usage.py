"""Synthetic Seppia 0.6.4 usage over the actual loopback gateway."""
import http.client
import http.server
import io
import json
import unittest

from scripts import local_inference_broker as broker


def frame(kind, **fields):
    return b"data: " + json.dumps(dict(type=kind, **fields)).encode() + b"\r\n\r\n"


def stream(start, delta):
    return (frame("message_start", message={"usage": start})
            + frame("content_block_delta", delta={"text": "ok"})
            + frame("message_delta", usage=delta, delta={"stop_reason": "end_turn"})
            + frame("message_stop"))


def adapt(raw, mime="text/event-stream"):
    response = io.BytesIO(raw)
    return b"".join(broker._seppia_messages(response, mime)) + response.read()


class UsageTests(unittest.TestCase):
    def test_dsh_final_usage_overwrites_start_including_zero(self):
        for cached in (0, 1234, 2440):
            with self.subTest(cached=cached):
                start = {"input_tokens": 2440, "output_tokens": 0}
                delta = {"cache_read_input_tokens": cached, "output_tokens": 12}
                raw = stream(start, delta)
                fixed = adapt(raw)
                usage = {}
                for line in fixed.splitlines():
                    if line.startswith(b"data:"):
                        event = json.loads(line[5:])
                        usage.update(event.get("message", event).get("usage", {}))
                self.assertEqual(usage["input_tokens"], 2440 - cached)
                self.assertEqual(sum(usage.values()), 2452)
                self.assertEqual(fixed, stream(start, dict(delta, input_tokens=2440 - cached))
                                 if cached else raw)
                self.assertEqual(adapt(fixed), fixed)

    def test_stream_does_not_read_ahead(self):
        line = frame("message_start", message={"usage": {"input_tokens": 2440}})
        response = io.BytesIO(line + b"data: [DONE]\n\n")
        self.assertEqual(next(broker._seppia_messages(response, "text/event-stream")),
                         line.splitlines(True)[0])
        self.assertLess(response.tell(), len(line))

    def test_modern_or_unrecognized_stream_unchanged(self):
        for raw in (
            stream({"input_tokens": 42, "cache_read_input_tokens": 10},
                   {"cache_read_input_tokens": 10}),
            stream({"input_tokens": 42}, {"input_tokens": 32, "cache_read_input_tokens": 10}),
            stream({"input_tokens": 42}, {"cache_read_input_tokens": 99}),
            stream({"input_tokens": 42}, {"cache_read_input_tokens": True}),
            b"data: invalid usage\n\n",
            b"data: " + b"x" * 1100000 + b"\n\n",
        ):
            self.assertTrue(adapt(raw) == raw)

    def test_nonstream_inclusive_usage(self):
        for cached in (0, 1234, 2440):
            obj = {"type": "message", "usage": {"input_tokens": 2440,
                                                "output_tokens": 12,
                                                "cache_read_input_tokens": cached}}
            fixed = adapt(json.dumps(obj).encode(), "application/json")
            obj["usage"]["input_tokens"] -= cached
            self.assertEqual(json.loads(fixed), obj)

    def test_gateway_opt_in_and_openai_passthrough(self):
        from contextlib import ExitStack
        from threading import Thread

        raw = stream({"input_tokens": 2440}, {"cache_read_input_tokens": 2440})

        class Model(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for offset in range(0, len(raw), 11):
                    self.wfile.write(raw[offset:offset + 11])

        with ExitStack() as stack:
            upstream = stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), Model))
            proxy = stack.enter_context(broker.ProxyServer(("127.0.0.1", 0), broker.Gateway))
            proxy.authority = f"127.0.0.1:{proxy.server_port}"
            proxy.model = "local"
            proxy.upstream = upstream.server_port
            proxy.tickets = broker.Tickets(60)
            for server in (upstream, proxy):
                thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
                thread.start()
                stack.callback(thread.join, 2)
                stack.callback(server.shutdown)
            for version, messages in ((None, True), ("0.6.4", False), ("0.6.4", True)):
                proxy.seppia_compat = version
                client = http.client.HTTPConnection(proxy.authority, timeout=3)
                stack.callback(client.close)
                token = proxy.tickets.issue()
                headers = {"x-api-key": token} if messages else {"Authorization": "Bearer " + token}
                path = "/v1/messages" if messages else "/v1/chat/completions"
                client.request("POST", path, b'{"model":"local","stream":true}', headers)
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), adapt(raw) if version and messages else raw)

