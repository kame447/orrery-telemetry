"""On-demand lifecycle for an explicit set of same-user inference services."""

from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import threading
import time


MAX_DOCUMENT = 65536
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,255}\Z")
UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,180}\.service\Z")


class LifecycleError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    unit: str
    upstream_port: int
    required_free_mib: int


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def private_document(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("lifecycle config must be an absolute path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                or meta.st_mode & 0o077 or meta.st_size > MAX_DOCUMENT):
            raise ValueError("lifecycle config must be private and owned by this user")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_DOCUMENT + 1)
        if len(data) > MAX_DOCUMENT:
            raise ValueError("lifecycle config is too large")
        return json.loads(data)
    finally:
        os.close(fd)


def configuration(document):
    if not isinstance(document, dict) or type(document.get("version")) is not int or document["version"] != 1:
        raise ValueError("unsupported lifecycle config")
    rows = document.get("models")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
        raise ValueError("invalid lifecycle model registrations")
    models = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
                "id", "label", "unit", "upstream_port", "required_free_mib"}:
            raise ValueError("invalid lifecycle model registration")
        if (not isinstance(row["id"], str) or not MODEL_ID.fullmatch(row["id"])
                or not isinstance(row["label"], str) or not 1 <= len(row["label"]) <= 256
                or any(ord(c) < 32 or ord(c) == 127 for c in row["label"])
                or not isinstance(row["unit"], str) or not UNIT_NAME.fullmatch(row["unit"])
                or not _integer(row["upstream_port"], 1, 65535)
                or not _integer(row["required_free_mib"], 1, 1048576)):
            raise ValueError("invalid lifecycle model registration")
        models.append(Model(**row))
    if (len({m.id for m in models}) != len(models) or len({m.unit for m in models}) != len(models)
            or len({m.upstream_port for m in models}) != len(models)):
        raise ValueError("duplicate lifecycle model, service, or upstream port")
    idle = document.get("idle_seconds", 300)
    if not _integer(idle, 60, 3600):
        raise ValueError("idle timeout must be between 60 and 3600 seconds")
    process_names = document.get("session_process_names", ["dsh"])
    if (not isinstance(process_names, list) or len(process_names) > 16
            or any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", p)
                   for p in process_names)):
        raise ValueError("invalid session process names")
    return models, idle, process_names


class System:
    def __init__(self, session_process_names=("dsh",), *, proc_root=Path("/proc")):
        self.session_process_names = frozenset(session_process_names)
        self.proc_root = Path(proc_root)

    def run(self, *args, timeout=8):
        try:
            result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, check=True, timeout=timeout)
            return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            raise LifecycleError("The local inference service could not be checked.") from None

    def state(self, model):
        return self.run("systemctl", "--user", "show", model.unit,
                        "-p", "ActiveState", "--value")

    def unit_pids(self, model):
        pid = self.run("systemctl", "--user", "show", model.unit, "-p", "MainPID", "--value")
        pids = {int(pid)} if pid.isdecimal() and int(pid) else set()
        group = self.run("systemctl", "--user", "show", model.unit, "-p", "ControlGroup", "--value")
        if group:
            if not group.startswith("/") or ".." in Path(group).parts:
                raise LifecycleError("The model service process group could not be identified.")
            try:
                raw = (Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs").read_text()
                pids.update(int(value) for value in raw.splitlines())
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                raise LifecycleError("The model service process group could not be checked.") from None
        return pids

    def start(self, model):
        self.run("systemctl", "--user", "start", "--no-block", model.unit)

    def stop(self, model):
        self.run("systemctl", "--user", "stop", "--no-block", model.unit)

    def gpu(self):
        raw = self.run("nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
                       "--format=csv,noheader,nounits", timeout=1)
        rows = raw.splitlines()
        if len(rows) != 1:
            raise LifecycleError("The configured single GPU could not be identified.")
        try:
            total, used, free = [int(v.strip()) for v in rows[0].split(",")]
        except ValueError:
            raise LifecycleError("GPU memory is unavailable.") from None
        if total <= 0 or not 0 <= used <= total or not 0 <= free <= total:
            raise LifecycleError("GPU memory is unavailable.")
        return {"total_mib": total, "used_mib": used, "free_mib": free}

    def compute_pids(self):
        raw = self.run("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits")
        if not raw:
            return set()
        try:
            return {int(v.strip()) for v in raw.splitlines()}
        except ValueError:
            raise LifecycleError("GPU activity is unavailable.") from None

    def ready(self, model):
        connection = http.client.HTTPConnection("127.0.0.1", model.upstream_port, timeout=2)
        try:
            connection.request("GET", "/v1/models")
            response = connection.getresponse()
            raw = response.read(1048577)
            if response.status != 200 or len(raw) > 1048576:
                return False
            data = json.loads(raw).get("data", [])
            return isinstance(data, list) and any(isinstance(m, dict) and m.get("id") == model.id
                                                  for m in data)
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def direct_clients(self, model):
        port = model.upstream_port
        return bool(self.run("ss", "-Htn", "state", "established",
                             f"( sport = :{port} or dport = :{port} )"))

    @staticmethod
    def _patch_model(value):
        path = Path(value)
        if not path.is_absolute() or path.name != "native.patch.json":
            raise ValueError("invalid managed patch")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o022 or meta.st_size > 1048576):
                raise ValueError("unsafe managed patch")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(1048577)
            if len(raw) > 1048576:
                raise ValueError("oversized managed patch")
            rows = json.loads(raw)
            if not isinstance(rows, list):
                raise ValueError("invalid managed patch")
            selected = [row for row in rows if isinstance(row, dict) and row.get("id") == "dsh-tui"]
            if len(selected) != 1 or not isinstance(selected[0].get("config"), dict):
                raise ValueError("invalid managed patch model")
            model = selected[0]["config"].get("model")
            if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
                raise ValueError("invalid managed patch model")
            return model
        finally:
            os.close(fd)

    def _session_matches(self, raw, model):
        # A prompt follows the literal -- in managed launches. It is neither
        # interpreted nor logged; it must not affect model/session matching.
        prefix = raw.split(b"\0--\0", 1)[0]
        args = prefix.decode("utf-8", "replace").split("\0")
        node = Path(args[0]).name in ("node", "nodejs")
        profiles = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "--profile"]
        if node and "orrery" in profiles:
            if len(prefix) > 65536 or profiles != ["orrery"]:
                return True
            patches = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "--patch"]
            if len(patches) != 1:
                return True
            try:
                return self._patch_model(patches[0]) == model.id
            except (OSError, ValueError, RecursionError):
                return True  # Recognized managed session with unknown model.
        if not any(Path(arg).name in self.session_process_names for arg in args[:3]):
            return False
        if len(prefix) > 65536:
            return True
        selectors = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in ("--model", "-m")]
        selectors.extend(arg.partition("=")[2] for arg in args if arg.startswith("--model="))
        return model.id in selectors

    def busy_sessions(self, model):
        # Only same-user managed model selectors are inspected. The inference
        # ticket, prompt, patch document, and process arguments stay private.
        count = 0
        if model is None:
            return count
        for entry in self.proc_root.glob("[0-9]*"):
            try:
                if entry.stat().st_uid != os.geteuid():
                    continue
                with (entry / "cmdline").open("rb") as stream:
                    raw = stream.read(65537)
                if self._session_matches(raw, model):
                    count += 1
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            except OSError:
                raise LifecycleError("Active local sessions could not be checked.") from None
        return count


class Manager:
    error_type = LifecycleError

    def __init__(self, models, *, system=None, idle_seconds=300, startup_seconds=150,
                 stop_seconds=30, clock=time.monotonic, sleep=time.sleep,
                 busy_sessions=None, config_path=None, config_document=None, adopt=True):
        self.models = {m.id: m for m in models}
        self.system = system or System()
        self.idle_seconds = idle_seconds
        self.startup_seconds = startup_seconds
        self.stop_seconds = stop_seconds
        self.clock, self.sleep = clock, sleep
        self.busy_sessions = busy_sessions or self.system.busy_sessions
        self.config_path = Path(config_path) if config_path else None
        self.config_document = config_document
        self.condition = threading.Condition(threading.RLock())
        self.current_model = None
        self.requested_model = None
        self.phase = "idle"
        self.active_requests = 0
        self.error = None
        self.operation = None
        self.transition = False
        self.idle_since = clock()
        self.retry_after = {}
        self.owned_pids = {}
        self.closed = threading.Event()
        if adopt:
            active = [m for m in models if self.system.state(m) not in ("inactive", "failed")]
            if len(active) > 1:
                raise ValueError("multiple configured inference services are already running")
            if active:
                self.current_model = active[0].id
                self.phase = "ready" if self.system.ready(active[0]) else "error"
                if self.phase == "error":
                    self.error = "An existing inference service is not ready."

    @classmethod
    def from_config(cls, path):
        document = private_document(path)
        models, idle, process_names = configuration(document)
        return cls(models, system=System(process_names), idle_seconds=idle,
                   config_path=path, config_document=document)

    def _snapshot(self, gpu=None, sessions=0):
        busy = self.active_requests or sessions or self.transition
        rows = []
        for model in self.models.values():
            state = "ready" if self.current_model == model.id and self.phase == "ready" else "unloaded"
            if self.current_model == model.id and self.phase == "error":
                state = "error"
            elif self.current_model == model.id and self.phase in ("loading", "stopping"):
                state = "stopping"
            if self.phase == "loading" and self.requested_model == model.id:
                state = "loading"
            can_load = not busy or (self.current_model == model.id and self.phase == "ready")
            reason = self.error if state == "error" else None
            if not self.current_model and gpu is not None and gpu["free_mib"] < model.required_free_mib:
                can_load = False
                reason = "There is not enough free GPU memory for this model."
            elif not self.current_model and gpu is None:
                # A newly accepted operation need not wait for GPU telemetry.
                # Status() supplies the actual sample; the worker always checks.
                reason = "GPU memory has not been checked."
            rows.append({"id": model.id, "label": model.label, "state": state,
                         "required_free_mib": model.required_free_mib,
                         "can_load": can_load,
                         "can_unload": not busy and self.current_model == model.id,
                         **({"reason": reason} if reason else {})})
        return {"supported": True, "phase": self.phase, "current_model": self.current_model,
                "requested_model": self.requested_model, "active_requests": self.active_requests,
                "active_sessions": sessions, "idle_seconds": self.idle_seconds,
                "gpu": gpu, "error": self.error, "models": rows,
                "operation": dict(self.operation) if self.operation else None}

    def status(self):
        try:
            gpu = self.system.gpu()
        except LifecycleError:
            gpu = None
        with self.condition:
            current = self.models.get(self.current_model)
        try:
            sessions = self.busy_sessions(current) if current else 0
        except LifecycleError:
            sessions = 1  # Unknown session state must not advertise an unload action.
        with self.condition:
            return self._snapshot(gpu, sessions)

    def catalog(self):
        return {"object": "list", "data": [
            {"id": m.id, "object": "model", "owned_by": "local", "display_name": m.label}
            for m in self.models.values()]}

    def _set_idle(self, seconds):
        if not _integer(seconds, 60, 3600):
            raise LifecycleError("Idle timeout must be between 60 and 3600 seconds.", 400)
        if self.config_path:
            document = private_document(self.config_path)
            if document != self.config_document:
                raise LifecycleError("The lifecycle config changed; reload the service before editing it.", 409)
            document["idle_seconds"] = seconds
            raw = (json.dumps(document, indent=2) + "\n").encode()
            fd, tmp = tempfile.mkstemp(prefix=".lifecycle-", dir=self.config_path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, self.config_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            self.config_document = document
        self.idle_seconds = seconds

    def control(self, document):
        if not isinstance(document, dict):
            raise LifecycleError("Invalid lifecycle request.", 400)
        action = document.get("action")
        fields = {"action"} | ({"idle_seconds"} if action == "configure" else {"model"} if action in ("load", "unload") else set())
        if set(document) - fields:
            raise LifecycleError("Unknown lifecycle request field.", 400)
        if action == "status":
            return 200, self.status()
        if action == "configure":
            with self.condition:
                self._set_idle(document.get("idle_seconds"))
            return 200, self.status()
        if action not in ("load", "unload"):
            raise LifecycleError("Unknown lifecycle action.", 400)
        model_id = document.get("model")
        if not isinstance(model_id, str) or model_id not in self.models:
            raise LifecycleError("Unknown registered model.", 400)
        with self.condition:
            if self.transition:
                if action == "load" and self.requested_model == model_id:
                    return 202, self._snapshot()
                raise LifecycleError("A model operation is already in progress.", 409)
            if action == "load" and self.current_model == model_id and self.phase == "ready":
                self.idle_since = self.clock()
                return 200, self._snapshot()
            if action == "unload" and self.current_model is None:
                return 200, self._snapshot()
            if action == "unload" and self.current_model != model_id:
                raise LifecycleError("The selected model is not the loaded model.", 409)
            if self.active_requests:
                raise LifecycleError("The current model is serving inference requests.", 409)
            if action == "load" and self.clock() < self.retry_after.get(model_id, 0):
                raise LifecycleError("Model startup is cooling down; retry shortly.", 409)
            self._begin(action, model_id)
            return 202, self._snapshot()

    def _begin(self, action, model_id, *, automatic=False):
        ready_model = self.current_model if self.phase == "ready" else None
        self.transition = True
        self.requested_model = model_id if action == "load" else None
        self.phase = "loading" if action == "load" else "stopping"
        self.error = None
        self.operation = {"id": secrets.token_hex(8), "status": "running", "action": action,
                          "model": model_id, "error": None, "automatic": automatic}
        threading.Thread(target=self._operate, args=(action, model_id, ready_model), daemon=True).start()

    def _wait(self, predicate, seconds):
        deadline = self.clock() + seconds
        while self.clock() < deadline and not self.closed.is_set():
            if predicate():
                return True
            self.sleep(0.2)
        return False

    def _unload(self, model, *, protect_sessions=True):
        unit_pids = self.system.unit_pids(model)
        pids = self.owned_pids.setdefault(model.id, set())
        pids.update(unit_pids)
        if self.system.state(model) not in ("inactive", "failed") or unit_pids:
            if protect_sessions and self.busy_sessions(model):
                raise LifecycleError("The current model still has active local agent sessions.", 409)
            if self.system.direct_clients(model):
                raise LifecycleError("The current model has an active direct connection.", 409)
            self.system.stop(model)

        def released():
            remaining = self.system.unit_pids(model)
            pids.update(remaining)
            return (self.system.state(model) in ("inactive", "failed") and not remaining
                    and not (self.system.compute_pids() & pids))

        if not self._wait(released, self.stop_seconds):
            raise LifecycleError("The model did not stop and release its GPU resources in time.")
        # Querying memory must succeed before claiming release or starting another model.
        self.system.gpu()
        with self.condition:
            self.current_model = None
            self.owned_pids.pop(model.id, None)

    def _load(self, model):
        if self.system.compute_pids():
            raise LifecycleError("The GPU is occupied by another compute job.", 409)
        if self.system.gpu()["free_mib"] < model.required_free_mib:
            raise LifecycleError("There is not enough free GPU memory for this model.", 409)
        # Starting can succeed even if its acknowledgement or readiness check
        # fails. Retain ownership until cleanup confirms the resources released.
        with self.condition:
            self.current_model = model.id
        try:
            self.system.start(model)
            if not self._wait(lambda: self.system.state(model) == "active" and self.system.ready(model),
                              self.startup_seconds):
                raise LifecycleError("The model did not become ready before the startup timeout.")
        except BaseException:
            self.retry_after[model.id] = self.clock() + 30
            if not self.system.direct_clients(model):
                self._unload(model, protect_sessions=False)
            raise

    def _operate(self, action, model_id, ready_model):
        try:
            with self.condition:
                old = self.models.get(self.current_model)
            if old:
                if action == "load":
                    foreign = self.system.compute_pids() - self.system.unit_pids(old)
                    if foreign:
                        raise LifecycleError("The GPU is also used by another compute job.", 409)
                self._unload(old)
            if action == "load":
                self._load(self.models[model_id])
            with self.condition:
                self.phase = "ready" if self.current_model else "idle"
                self.operation["status"] = "succeeded"
        except (LifecycleError, OSError, ValueError) as exc:
            message = str(exc) if isinstance(exc, LifecycleError) else "The local model operation failed."
            with self.condition:
                self.error = message
                self.phase = ("ready" if self.current_model and self.current_model == ready_model
                              and isinstance(exc, LifecycleError) and exc.status == 409 else "error")
                self.operation.update(status="failed", error=message,
                                      http_status=exc.status if isinstance(exc, LifecycleError) else 503)
        finally:
            with self.condition:
                self.transition = False
                self.requested_model = None
                self.idle_since = self.clock()
                self.condition.notify_all()

    @contextmanager
    def request(self, model_id):
        if model_id not in self.models:
            raise LifecycleError("Unknown registered model.", 403)
        deadline = time.monotonic() + self.startup_seconds + self.stop_seconds + 10
        with self.condition:
            inspect = (not self.transition and self.current_model == model_id
                       and self.phase == "ready")
        if inspect and self.system.state(self.models[model_id]) in ("inactive", "failed"):
            with self.condition:
                if not self.transition and self.current_model == model_id and not self.active_requests:
                    self.current_model = None
                    self.phase = "idle"
        with self.condition:
            # A demand racing the automatic unload waits for that stop and then
            # reloads. An explicit operator stop is not silently reversed.
            while self.transition and (self.operation or {}).get("automatic"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LifecycleError("The model operation is still in progress.")
                self.condition.wait(min(remaining, 1))
            if not self.transition and not (self.current_model == model_id and self.phase == "ready"):
                self.control({"action": "load", "model": model_id})
            if self.transition and self.requested_model != model_id:
                raise LifecycleError("A different model operation is in progress.", 409)
            while self.transition:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LifecycleError("The model operation is still in progress.")
                self.condition.wait(min(remaining, 1))
            if self.current_model != model_id or self.phase != "ready":
                raise LifecycleError(self.error or "The selected model is not ready.",
                                     (self.operation or {}).get("http_status", 503))
            self.active_requests += 1
        try:
            yield self.models[model_id].upstream_port
        finally:
            with self.condition:
                self.active_requests -= 1
                if not self.active_requests:
                    self.idle_since = self.clock()

    def reap(self):
        with self.condition:
            observed = self.current_model if not self.transition and not self.active_requests else None
        if observed:
            model = self.models[observed]
            try:
                occupied = self.busy_sessions(model) or self.system.direct_clients(model)
            except LifecycleError:
                occupied = True
            if occupied:
                with self.condition:
                    if not self.transition and self.current_model == observed:
                        self.idle_since = self.clock()
                return False
        with self.condition:
            if (not self.transition and not self.active_requests and self.current_model
                    and self.phase == "ready" and self.clock() - self.idle_since >= self.idle_seconds):
                self._begin("unload", self.current_model, automatic=True)
                return True
            return False

    def loop(self):
        while not self.closed.wait(5):
            self.reap()

    def close(self):
        self.closed.set()
