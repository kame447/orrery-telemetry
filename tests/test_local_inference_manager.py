import importlib.util
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import socket
import struct
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scripts/local_inference_manager.py"
if not SOURCE.exists():
    SOURCE = Path(__file__).with_name("local_inference_manager.py")
SPEC = importlib.util.spec_from_file_location("test_manager_runtime", SOURCE)
M = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = M
SPEC.loader.exec_module(M)
A = M.Model("model-a", "Model A", "model-a.service", 18001, 20000)
B = M.Model("model-b", "Model B", "model-b.service", 18002, 19000)


class FakeSystem:
    def __init__(self):
        self.states = {A.id: "inactive", B.id: "inactive"}
        self.events = []
        self.foreign = set()
        self.direct = set()
        self.sessions = {}
        self.free = 24000
        self.healthy = threading.Event()
        self.healthy.set()
        self.stop_allowed = threading.Event()
        self.stop_allowed.set()
        self.stale_pids = set()

    def state(self, model):
        return self.states[model.id]

    def unit_pids(self, model):
        return {101 if model == A else 102} if self.states[model.id] != "inactive" else set()

    def start(self, model):
        self.events.append(("start", model.id))
        self.states[model.id] = "active"

    def stop(self, model):
        self.events.append(("stop", model.id))
        if self.stop_allowed.is_set():
            self.states[model.id] = "inactive"

    def gpu(self):
        used = 20000 if any(s == "active" for s in self.states.values()) else 0
        return {"total_mib": 24000, "used_mib": used, "free_mib": self.free - used}

    def compute_pids(self):
        return self.foreign | self.stale_pids | {
            101 if model == A else 102 for model in (A, B) if self.states[model.id] == "active"}

    def ready(self, model):
        return self.states[model.id] == "active" and self.healthy.is_set()

    def direct_clients(self, model):
        return model.id in self.direct

    def busy_sessions(self, model):
        return self.sessions.get(model.id, 0)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.system = FakeSystem()
        self.manager = M.Manager([A, B], system=self.system, idle_seconds=0.01,
                                 startup_seconds=0.15, stop_seconds=0.15,
                                 sleep=lambda n: time.sleep(min(n, 0.005)))

    def tearDown(self):
        self.manager.close()

    def settle(self):
        deadline = time.monotonic() + 2
        with self.manager.condition:
            while self.manager.transition and time.monotonic() < deadline:
                self.manager.condition.wait(0.01)
        self.assertFalse(self.manager.transition)
        return self.manager.status()

    def test_catalog_is_passive_and_keeps_unloaded_models_available(self):
        self.assertEqual([r["id"] for r in self.manager.catalog()["data"]], [A.id, B.id])
        self.assertTrue(all("status" not in r for r in self.manager.catalog()["data"]))
        self.assertEqual(self.manager.status()["phase"], "idle")
        self.assertEqual(self.system.events, [])

    def test_request_starts_and_holds_lease_until_response_finishes(self):
        with self.manager.request(A.id) as port:
            self.assertEqual(port, A.upstream_port)
            self.assertEqual(self.manager.status()["active_requests"], 1)
            with self.assertRaises(M.LifecycleError) as error:
                self.manager.control({"action": "unload", "model": A.id})
            self.assertEqual(error.exception.status, 409)
            self.manager.idle_since -= 100
            self.assertFalse(self.manager.reap())
        self.assertEqual(self.manager.active_requests, 0)

    def test_concurrent_same_model_requests_start_once(self):
        entered = threading.Barrier(3)
        leave = threading.Barrier(3)
        failures = []
        def run():
            try:
                with self.manager.request(A.id):
                    entered.wait(1)
                    leave.wait(1)
            except Exception as error:
                failures.append(error)
        workers = [threading.Thread(target=run) for _ in range(2)]
        for worker in workers:
            worker.start()
        try:
            entered.wait(1)
            self.assertEqual(self.manager.active_requests, 2)
            self.assertEqual(self.system.events, [("start", A.id)])
        finally:
            leave.wait(1)
            for worker in workers:
                worker.join(1)
        self.assertEqual(failures, [])

    def test_switch_waits_for_unload_then_starts_selected_model(self):
        with self.manager.request(A.id):
            pass
        code, status = self.manager.control({"action": "load", "model": B.id})
        self.assertEqual(code, 202)
        self.assertEqual(status["requested_model"], B.id)
        status = self.settle()
        self.assertEqual(status["current_model"], B.id)
        self.assertEqual(status["phase"], "ready")
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id), ("start", B.id)])

    def test_different_model_conflicts_with_active_inference(self):
        with self.manager.request(A.id):
            with self.assertRaises(M.LifecycleError) as error:
                with self.manager.request(B.id):
                    pass
            self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_same_model_pending_requests_share_operation(self):
        self.system.healthy.clear()
        first, first_state = self.manager.control({"action": "load", "model": A.id})
        second, second_state = self.manager.control({"action": "load", "model": A.id})
        self.assertEqual((first, second), (202, 202))
        self.assertEqual(first_state["operation"]["id"], second_state["operation"]["id"])
        self.system.healthy.set()
        self.settle()
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_status_is_responsive_while_model_is_loading(self):
        self.system.healthy.clear()
        self.manager.control({"action": "load", "model": A.id})
        started = time.monotonic()
        status = self.manager.status()
        self.assertLess(time.monotonic() - started, 0.05)
        self.assertEqual(status["phase"], "loading")
        self.system.healthy.set()
        self.settle()

    def test_idle_releases_and_next_request_reloads(self):
        with self.manager.request(A.id):
            pass
        self.manager.idle_since -= 1
        self.assertTrue(self.manager.reap())
        self.assertEqual(self.settle()["phase"], "idle")
        self.assertEqual(self.system.gpu()["used_mib"], 0)
        with self.manager.request(A.id):
            self.assertEqual(self.manager.current_model, A.id)
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id), ("start", A.id)])

    def test_idle_timer_starts_after_the_last_session_finishes(self):
        with self.manager.request(A.id):
            pass
        self.manager.idle_since -= 100
        self.system.sessions[A.id] = 1
        self.assertFalse(self.manager.reap())
        self.system.sessions[A.id] = 0
        self.assertFalse(self.manager.reap())
        self.manager.idle_since -= 1
        self.assertTrue(self.manager.reap())
        self.assertEqual(self.settle()["phase"], "idle")

    def test_new_request_racing_idle_stop_waits_and_reloads(self):
        with self.manager.request(A.id):
            pass
        entered, release = threading.Event(), threading.Event()
        original = self.system.stop
        def delayed_stop(model):
            entered.set()
            release.wait(1)
            original(model)
        self.system.stop = delayed_stop
        self.manager.idle_since -= 1
        self.assertTrue(self.manager.reap())
        self.assertTrue(entered.wait(1))
        results = []
        def request():
            try:
                with self.manager.request(A.id) as port:
                    results.append(port)
            except Exception as error:
                results.append(error)
        worker = threading.Thread(target=request)
        worker.start()
        release.set()
        worker.join(2)
        self.assertEqual(results, [A.upstream_port])
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id), ("start", A.id)])

    def test_conflicting_model_cannot_interrupt_a_load(self):
        self.system.healthy.clear()
        self.manager.control({"action": "load", "model": A.id})
        with self.assertRaises(M.LifecycleError) as error:
            self.manager.control({"action": "load", "model": B.id})
        self.assertEqual(error.exception.status, 409)
        self.system.healthy.set()
        self.settle()
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_live_session_blocks_switch_but_not_existing_model_requests(self):
        with self.manager.request(A.id):
            pass
        self.system.sessions[A.id] = 1
        self.manager.control({"action": "load", "model": B.id})
        status = self.settle()
        self.assertEqual(status["current_model"], A.id)
        self.assertEqual(status["operation"]["http_status"], 409)
        with self.manager.request(A.id):
            pass
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_direct_connection_blocks_unload(self):
        with self.manager.request(A.id):
            pass
        self.system.direct.add(A.id)
        self.manager.control({"action": "unload", "model": A.id})
        status = self.settle()
        self.assertEqual(status["current_model"], A.id)
        self.assertIn("direct connection", status["error"])
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_foreign_compute_job_is_not_stopped(self):
        self.system.foreign.add(999)
        with self.assertRaises(M.LifecycleError) as error:
            with self.manager.request(A.id):
                pass
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.system.events, [])
        self.assertEqual(self.system.foreign, {999})

    def test_foreign_job_prevents_switch_before_current_is_stopped(self):
        with self.manager.request(A.id):
            pass
        self.system.foreign.add(999)
        self.manager.control({"action": "load", "model": B.id})
        self.assertEqual(self.settle()["current_model"], A.id)
        self.assertEqual(self.system.events, [("start", A.id)])

    def test_insufficient_memory_does_not_start_service(self):
        self.system.free = 18000
        with self.assertRaises(M.LifecycleError) as error:
            with self.manager.request(A.id):
                pass
        self.assertIn("not enough free", str(error.exception))
        self.assertEqual(self.system.events, [])

    def test_start_timeout_cleans_up_and_applies_backoff(self):
        self.system.healthy.clear()
        with self.assertRaises(M.LifecycleError):
            with self.manager.request(A.id):
                pass
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id)])
        self.assertIsNone(self.manager.current_model)
        with self.assertRaises(M.LifecycleError) as error:
            self.manager.control({"action": "load", "model": A.id})
        self.assertIn("cooling down", str(error.exception))

    def test_failed_stop_never_starts_replacement(self):
        with self.manager.request(A.id):
            pass
        self.system.stop_allowed.clear()
        self.manager.control({"action": "load", "model": B.id})
        status = self.settle()
        self.assertEqual(status["phase"], "error")
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id)])

    def test_failed_start_and_cleanup_can_be_unloaded_from_controls(self):
        self.system.healthy.clear()
        self.system.stop_allowed.clear()
        self.manager.control({"action": "load", "model": A.id})
        status = self.settle()
        self.assertEqual(status["phase"], "error")
        self.assertEqual(status["current_model"], A.id)
        row = next(row for row in status["models"] if row["id"] == A.id)
        self.assertEqual(row["state"], "error")
        self.assertTrue(row["can_unload"])
        self.assertEqual(status["gpu"]["used_mib"], 20000)

        # A busy-client conflict must not promote an unready service to ready.
        self.system.direct.add(A.id)
        self.manager.control({"action": "unload", "model": A.id})
        status = self.settle()
        self.assertEqual(status["phase"], "error")
        self.assertEqual(status["operation"]["http_status"], 409)
        self.system.direct.clear()

        self.system.stop_allowed.set()
        code, _ = self.manager.control({"action": "unload", "model": A.id})
        self.assertEqual(code, 202)
        status = self.settle()
        self.assertEqual(status["phase"], "idle")
        self.assertIsNone(status["current_model"])
        self.assertEqual(status["operation"]["status"], "succeeded")
        self.assertEqual(status["gpu"]["used_mib"], 0)
        self.assertEqual(self.system.events, [("start", A.id), ("stop", A.id), ("stop", A.id)])

    def test_gpu_release_is_checked_even_after_unit_is_inactive(self):
        with self.manager.request(A.id):
            pass
        self.system.stale_pids.add(101)
        self.manager.control({"action": "load", "model": B.id})
        self.assertEqual(self.settle()["phase"], "error")
        self.assertNotIn(("start", B.id), self.system.events)
        self.manager.control({"action": "unload", "model": A.id})
        status = self.settle()
        self.assertEqual(status["phase"], "error")
        self.assertEqual(status["current_model"], A.id)
        self.assertTrue(next(row for row in status["models"] if row["id"] == A.id)["can_unload"])
        self.system.stale_pids.clear()
        self.manager.control({"action": "unload", "model": A.id})
        status = self.settle()
        self.assertEqual(status["phase"], "idle")
        self.assertIsNone(status["current_model"])

    def test_exception_releases_request_lease(self):
        with self.assertRaises(RuntimeError):
            with self.manager.request(A.id):
                raise RuntimeError("client disconnect")
        self.assertEqual(self.manager.active_requests, 0)

    def test_external_stop_is_detected_on_next_request(self):
        with self.manager.request(A.id):
            pass
        self.system.states[A.id] = "inactive"
        with self.manager.request(A.id):
            pass
        self.assertEqual(self.system.events, [("start", A.id), ("start", A.id)])

    def test_unknown_fields_and_model_ids_cannot_select_commands(self):
        for document in [{"action": "load", "model": "unknown"},
                         {"action": "load", "model": A.id, "command": "anything"},
                         {"action": "configure", "idle_seconds": True},
                         {"action": "configure", "idle_seconds": 0}]:
            with self.assertRaises(M.LifecycleError) as error:
                self.manager.control(document)
            self.assertEqual(error.exception.status, 400)
        self.assertEqual(self.system.events, [])


class ConfigurationTests(unittest.TestCase):
    def document(self):
        return {"version": 1, "idle_seconds": 300, "models": [A.__dict__, B.__dict__]}

    def test_valid_configuration(self):
        models, idle, _ = M.configuration(self.document())
        self.assertEqual(models, [A, B])
        self.assertEqual(idle, 300)

    def test_unit_and_port_are_validated(self):
        for key, value in [("unit", "../bad.service"), ("unit", "ok.service;whoami"),
                           ("upstream_port", 0), ("required_free_mib", True)]:
            doc = self.document()
            doc["models"] = [dict(A.__dict__, **{key: value})]
            with self.assertRaises(ValueError):
                M.configuration(doc)

    def test_duplicate_ids_units_or_ports_are_rejected(self):
        for duplicate in [dict(B.__dict__, id=A.id), dict(B.__dict__, unit=A.unit),
                          dict(B.__dict__, upstream_port=A.upstream_port)]:
            doc = self.document()
            doc["models"] = [A.__dict__, duplicate]
            with self.assertRaises(ValueError):
                M.configuration(doc)

    def test_private_file_required_and_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps(self.document()))
            path.chmod(0o600)
            self.assertEqual(M.private_document(path), self.document())
            link = path.with_name("link.json")
            link.symlink_to(path)
            with self.assertRaises(OSError):
                M.private_document(link)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                M.private_document(path)

    def test_idle_setting_persists_without_rewriting_model_registrations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            doc = self.document()
            path.write_text(json.dumps(doc))
            path.chmod(0o600)
            manager = M.Manager([A, B], system=FakeSystem(), config_path=path, config_document=doc)
            try:
                code, status = manager.control({"action": "configure", "idle_seconds": 600})
                self.assertEqual(code, 200)
                self.assertEqual(status["idle_seconds"], 600)
                self.assertEqual(json.loads(path.read_text())["models"], doc["models"])
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                changed = json.loads(path.read_text())
                changed["models"] = [A.__dict__]
                path.write_text(json.dumps(changed))
                with self.assertRaises(M.LifecycleError) as error:
                    manager.control({"action": "configure", "idle_seconds": 120})
                self.assertEqual(error.exception.status, 409)
            finally:
                manager.close()


class SessionDetectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.patch = self.root / "native.patch.json"
        self.patch.write_text(json.dumps([
            {"id": "agent-default-model", "config": {"model": B.id}},
            {"id": "dsh-tui", "config": {"provider": "deepseek-official", "model": A.id}}
        ]))
        self.patch.chmod(0o600)
        self.system = M.System(proc_root=self.root / "proc")

    def tearDown(self):
        self.directory.cleanup()

    def process(self, args):
        directory = self.root / "proc/42"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in args) + b"\0")

    def test_actual_managed_node_patch_identifies_only_selected_model(self):
        self.process(["/usr/bin/node", "/opt/dsh/index.js", "--profile", "orrery", "--patch",
                      str(self.patch), "--", "private prompt"])
        self.assertEqual(self.system.busy_sessions(A), 1)
        self.assertEqual(self.system.busy_sessions(B), 0)

    def test_long_prompt_does_not_hide_valid_selector_or_match_prompt_model(self):
        self.process(["/usr/bin/node", "/opt/dsh/index.js", "--profile", "orrery", "--patch",
                      str(self.patch), "--", "--model model-b " + "x" * 70000])
        self.assertEqual(self.system.busy_sessions(A), 1)
        self.assertEqual(self.system.busy_sessions(B), 0)

    def test_unrelated_large_process_does_not_pin_any_model(self):
        self.process(["/usr/bin/python3", "-c", "x" * 70000])
        self.assertEqual(self.system.busy_sessions(A), 0)

    def test_unknown_managed_patch_fails_closed(self):
        self.process(["/usr/bin/node", "/opt/dsh/index.js", "--profile", "orrery", "--patch",
                      str(self.patch)])
        self.patch.write_text("not json")
        self.assertEqual(self.system.busy_sessions(A), 1)
        self.assertEqual(self.system.busy_sessions(B), 1)

    def test_writable_patch_is_not_trusted(self):
        self.process(["/usr/bin/node", "/opt/dsh/index.js", "--profile", "orrery", "--patch",
                      str(self.patch)])
        self.patch.chmod(0o666)
        self.assertEqual(self.system.busy_sessions(B), 1)

    def test_simple_dsh_selector_remains_supported(self):
        self.process(["/usr/bin/dsh", "--model", B.id, "--", "--model model-a"])
        self.assertEqual(self.system.busy_sessions(A), 0)
        self.assertEqual(self.system.busy_sessions(B), 1)


BROKER_SPEC = importlib.util.spec_from_file_location("test_lifecycle_broker", ROOT / "scripts/local_inference_broker.py")
BROKER = importlib.util.module_from_spec(BROKER_SPEC)
BROKER_SPEC.loader.exec_module(BROKER)


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        document = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.models.append(document["model"])
        self.server.entered.set()
        self.server.resume.wait(2)
        raw = json.dumps({"model": document["model"], "choices": [{"message": {"content": "OK"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        self.backend.models = []
        self.backend.entered = threading.Event()
        self.backend.resume = threading.Event()
        self.backend.resume.set()
        self.model = M.Model(A.id, A.label, A.unit, self.backend.server_port, A.required_free_mib)
        self.system = FakeSystem()
        self.manager = M.Manager([self.model], system=self.system)
        self.proxy = BROKER.ProxyServer(("127.0.0.1", 0), BROKER.Gateway)
        self.proxy.tickets = BROKER.Tickets(60)
        self.proxy.authority = f"127.0.0.1:{self.proxy.server_port}"
        self.proxy.upstream = self.backend.server_port
        self.proxy.model = A.id
        self.proxy.lifecycle = self.manager
        for server in (self.backend, self.proxy):
            threading.Thread(target=lambda s=server: s.serve_forever(poll_interval=0.01), daemon=True).start()

    def tearDown(self):
        self.backend.resume.set()
        self.manager.close()
        for server in (self.proxy, self.backend):
            server.shutdown()
            server.server_close()

    def call(self, method, *, authorized=True, model=A.id):
        connection = http.client.HTTPConnection("127.0.0.1", self.proxy.server_port, timeout=4)
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.proxy.tickets.issue()
        path = "/v1/models" if method == "GET" else "/v1/chat/completions"
        document = None if method == "GET" else json.dumps({"model": model, "messages": []})
        try:
            connection.request(method, path, body=document, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_authenticated_catalog_is_passive(self):
        code, raw = self.call("GET")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["data"][0]["id"], A.id)
        self.assertEqual(self.system.events, [])

    def test_unauthorized_or_unregistered_request_cannot_start(self):
        self.assertEqual(self.call("POST", authorized=False)[0], 401)
        self.assertEqual(self.call("POST", model="unregistered")[0], 403)
        self.assertEqual(self.system.events, [])
        self.assertEqual(self.backend.models, [])

    def test_selected_model_is_forwarded_and_lease_covers_response(self):
        self.backend.resume.clear()
        result = []
        worker = threading.Thread(target=lambda: result.append(self.call("POST")))
        worker.start()
        try:
            self.assertTrue(self.backend.entered.wait(2))
            self.assertEqual(self.manager.active_requests, 1)
            with self.assertRaises(M.LifecycleError) as error:
                self.manager.control({"action": "unload", "model": A.id})
            self.assertEqual(error.exception.status, 409)
        finally:
            self.backend.resume.set()
            worker.join(3)
        self.assertEqual(result[0][0], 200)
        self.assertEqual(json.loads(result[0][1])["model"], A.id)
        self.assertEqual(self.backend.models, [A.id])
        self.assertEqual(self.manager.active_requests, 0)

    def test_legacy_single_model_route_is_unchanged(self):
        self.proxy.lifecycle = None
        code, _ = self.call("POST")
        self.assertEqual(code, 200)
        self.assertEqual(self.system.events, [])


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux same-user lifecycle socket")
class ManagementSocketTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = str(Path(self.directory.name) / "lifecycle.sock")
        self.system = FakeSystem()
        self.manager = M.Manager([A, B], system=self.system)
        self.server = BROKER.TokenServer(self.path, BROKER.LifecycleController)
        os.chmod(self.path, 0o600)
        self.server.manager = self.manager
        threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.manager.close()
        self.directory.cleanup()

    def call(self, raw):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(self.path)
            client.sendall(raw)
            client.shutdown(socket.SHUT_WR)
            return json.loads(client.makefile("rb").readline(65537))

    def test_status_and_load_use_bounded_json_protocol(self):
        result = self.call(b'{"action":"status"}\n')
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["body"]["phase"], "idle")
        result = self.call(b'{"action":"load","model":"model-a"}\n')
        self.assertEqual(result["status"], 202)

    def test_malformed_or_oversized_requests_are_rejected(self):
        for raw in [b'{}', b'{"action":"unknown"}\n', b' ' * 4097 + b'\n']:
            self.assertEqual(self.call(raw)["status"], 400)
        self.assertEqual(self.system.events, [])


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux peer credential framing")
class ControllerPeerTests(unittest.TestCase):
    def test_other_uid_never_reaches_manager(self):
        class ForeignPeer:
            def getsockopt(self, *args):
                return struct.pack("3i", 1, os.geteuid() + 1, 1)
        controller = object.__new__(BROKER.LifecycleController)
        controller.connection = ForeignPeer()
        # No server/rfile attributes: touching either would fail this test.
        controller.handle()


if __name__ == "__main__":
    unittest.main()
