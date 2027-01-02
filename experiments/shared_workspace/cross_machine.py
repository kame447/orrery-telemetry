"""Two-machine synthetic-file experiment via an existing authorized SSH alias.

No listener, cloud credentials, GPU, or production paths. Run from a checkout.
The remote directory must be a new private temporary fixture directory and
contain this script and coordinator.py. Only fixed synthetic object names and
content are used. Results omit editor tickets and machine identities.
"""
import argparse
import base64
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import statistics
import subprocess
import sys
import time
import uuid

from coordinator import Busy, Coordinator, Lease, MockStore

A = "resource://fixture/document.txt"
B = "resource://fixture/alias.txt"
FIXTURE = "orrery-shared-fixture-"
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ServerAliveInterval=3", "-o", "ServerAliveCountMax=2"]


def op():
    return uuid.uuid4().hex


def fixture_path(root, trial):
    root = Path(root)
    if (not root.is_absolute() or root.is_symlink()
            or root.parent != Path("/tmp")
            or not re.fullmatch(FIXTURE + r"[A-Za-z0-9]{6,32}", root.name)
            or not root.is_dir() or root.stat().st_uid != os.getuid()
            or root.stat().st_mode & 0o077
            or not 0 <= trial < 100):
        raise ValueError("expected a private /tmp synthetic fixture directory")
    return root / f"trial-{trial}"


def service(root, trial, *, initialize=False):
    path = fixture_path(root, trial)
    if initialize:
        path.mkdir(mode=0o700)
    if not path.is_dir() or path.is_symlink():
        raise ValueError("fixture trial not initialized")
    store = MockStore(path / "storage.sqlite")
    coordinator = Coordinator(path / "authority.sqlite", store)
    if initialize:
        store.seed("file", b"initial", [A, B])
    return store, coordinator


def encode(lease):
    value = asdict(lease)
    value["data"] = base64.b64encode(lease.data).decode("ascii")
    return value


def decode(value):
    value = dict(value)
    value["data"] = base64.b64decode(value["data"], validate=True)
    return Lease(**value)


def emit(value):
    print(json.dumps(value), flush=True)


def worker(args):
    store, coordinator = service(args.root, args.trial, initialize=args.command == "init")
    if args.command == "init":
        emit({"initialized": True})
    elif args.command == "acquire":
        emit(encode(coordinator.acquire(A, "mac")))
    elif args.command == "save":
        value = json.load(sys.stdin)
        lease = decode(value["lease"])
        # The synthetic protocol does not accept arbitrary content.
        if lease.data != b"initial":
            raise ValueError("unexpected fixture base")
        version = coordinator.save_and_release(lease, value["operation"], b"initial-A")
        emit({"version": version})
    elif args.command == "read":
        snapshot = store.read("file")
        emit({"version": snapshot.version, "matches": snapshot.data == b"initial-A-B"})
    else:
        started = time.monotonic()
        observed = False
        while time.monotonic() - started < 15:
            try:
                lease = coordinator.acquire(B, "lab")
            except Busy:
                if not observed:
                    emit({"state": "blocked"})
                    observed = True
                time.sleep(.05)
                continue
            wait_ms = (time.monotonic() - started) * 1000
            correct = (lease.base_version, lease.data) == (2, b"initial-A")
            if not correct:
                coordinator.abandon(lease)
                raise RuntimeError("handoff did not match confirmed version")
            version = coordinator.save_and_release(lease, op(), lease.data + b"-B")
            emit({"state": "complete", "observed_lock": observed, "matched": correct,
                  "wait_ms": round(wait_ms, 3), "version": version})
            return
        raise TimeoutError("fixture lock not released within bound")


def remote_command(host, root, trial, command):
    script = str(Path(root) / "cross_machine.py")
    return [*SSH, host, shlex.join(["python3", script, "worker", "--root", root,
                                    "--trial", str(trial), command])]


def remote(host, root, trial, command, value=None):
    start = time.monotonic()
    result = subprocess.run(remote_command(host, root, trial, command),
                            input=json.dumps(value) if value is not None else "",
                            text=True, capture_output=True, check=True, timeout=20)
    return json.loads(result.stdout), (time.monotonic() - start) * 1000


def experiment(host, root, trials):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", host):
        raise ValueError("use an existing SSH host alias")
    waits, saves, acquires = [], [], []
    correct = blocked = 0
    for i in range(trials):
        remote(host, root, i, "init")
        lease, acquire_ms = remote(host, root, i, "acquire")
        child = subprocess.Popen(remote_command(host, root, i, "wait"), text=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                if not selector.select(10):
                    raise TimeoutError("waiting editor did not announce lock")
            if json.loads(child.stdout.readline()) != {"state": "blocked"}:
                raise RuntimeError("expected an occupied lock")
            saved, save_ms = remote(host, root, i, "save", {"lease": lease, "operation": op()})
            if saved != {"version": 2}:
                raise RuntimeError("unexpected first save")
            output, error = child.communicate(timeout=20)
            if child.returncode:
                raise RuntimeError(f"remote fixture failed: {error[-500:]}")
            completed = json.loads(output)
            result, _ = remote(host, root, i, "read")
            if completed["state"] != "complete" or completed["version"] != 3:
                raise RuntimeError("unexpected second save")
            correct += completed["matched"] and result == {"version": 3, "matches": True}
            blocked += completed["observed_lock"]
            waits.append(completed["wait_ms"])
            saves.append(round(save_ms, 3))
            acquires.append(round(acquire_ms, 3))
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.communicate(timeout=3)
    return {"trials": trials, "transport": "existing SSH; storage and authority on Linux",
            "observed_lock": blocked, "correct_handoff": correct,
            "wait_ms": waits, "wait_median_ms": round(statistics.median(waits), 3),
            "mac_acquire_roundtrip_ms": acquires,
            "mac_save_roundtrip_ms": saves,
            "mac_save_roundtrip_median_ms": round(statistics.median(saves), 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("worker")
    p.add_argument("--root", required=True)
    p.add_argument("--trial", required=True, type=int)
    p.add_argument("command", choices=["init", "acquire", "save", "wait", "read"])
    p = sub.add_parser("run")
    p.add_argument("--host", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--trials", type=int, default=5, choices=range(1, 21))
    args = parser.parse_args()
    if args.mode == "worker":
        worker(args)
    else:
        emit(experiment(args.host, args.root, args.trials))


if __name__ == "__main__":
    main()
