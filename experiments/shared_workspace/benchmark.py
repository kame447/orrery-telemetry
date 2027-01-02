"""Compare concurrent version checks with serialized edits on synthetic data."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import statistics
import tempfile
from threading import Event
import time
import uuid
from coordinator import Busy, Conflict, Coordinator, MockStore

A, B = "resource://fixture/document.txt", "resource://fixture/alias.txt"
TRIALS = 20
HOLD = 0.05
RETRY = 0.005


def operation():
    return uuid.uuid4().hex


def run(root):
    baseline_conflicts = serialized_conflicts = matched = blocked = 0
    waits, saves = [], []
    for i in range(TRIALS):
        d = root / str(i)
        d.mkdir()
        store = MockStore(d / "store.sqlite")
        store.seed("baseline", b"initial", ["resource://fixture/baseline.txt"])
        first = store.read("baseline")
        second = store.read("baseline")
        store.save("baseline", first.version, operation(), first.data + b"-A")
        try:
            store.save("baseline", second.version, operation(), second.data + b"-B")
        except Conflict:
            baseline_conflicts += 1
        store.seed("shared", b"initial", [A, B])
        coordinator = Coordinator(d / "authority.sqlite", store)
        lease = coordinator.acquire(A, "Mac")
        ready = Event()

        def other_editor():
            start = time.perf_counter()
            failed = 0
            while time.perf_counter() - start < 5:
                try:
                    next_lease = coordinator.acquire(B, "lab")
                except Busy:
                    failed += 1
                    ready.set()
                    time.sleep(RETRY)
                    continue
                return next_lease, (time.perf_counter() - start) * 1000, failed
            raise TimeoutError("fixture wait exceeded 5 seconds")

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(other_editor)
            assert ready.wait(2), "second editor must observe the held lease"
            time.sleep(HOLD)
            start = time.perf_counter()
            coordinator.save_and_release(lease, operation(), lease.data + b"-A")
            saves.append((time.perf_counter() - start) * 1000)
            next_lease, wait, failures = future.result()
        waits.append(wait)
        blocked += failures > 0
        matched += (next_lease.base_version, next_lease.data) == (2, b"initial-A")
        try:
            coordinator.save_and_release(next_lease, operation(), next_lease.data + b"-B")
        except Conflict:
            serialized_conflicts += 1
        assert store.read("shared").data == b"initial-A-B"
    return dict(trials=TRIALS, injected_first_editor_hold_ms=HOLD*1000,
                retry_interval_ms=RETRY*1000,
                baseline_version_conflicts=baseline_conflicts,
                serialized_version_conflicts=serialized_conflicts,
                second_editor_observed_lock=blocked, correct_handoff=matched,
                second_editor_wait_ms=[round(x, 3) for x in waits],
                second_editor_wait_median_ms=round(statistics.median(waits), 3),
                second_editor_wait_max_ms=round(max(waits), 3),
                first_save_and_confirmation_median_ms=round(statistics.median(saves), 3))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="shared-workspace-fixture-") as directory:
        print(json.dumps(run(Path(directory)), indent=2))
