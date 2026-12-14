from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import uuid

import pytest

from experiments.shared_workspace.coordinator import Busy, Conflict, Coordinator, MockStore, Uncertain, resource_name


A = "resource://research/folder/file.txt"
B = "resource://research/alias.txt"
C = "resource://research/another.txt"


@pytest.fixture
def service(tmp_path):
    store = MockStore(tmp_path / "storage.sqlite")
    store.seed("file-1", b"initial", [A, B])
    store.seed("file-2", b"other", [C])
    return store, Coordinator(tmp_path / "authority.sqlite", store)


def op():
    return uuid.uuid4().hex


def test_aliases_share_one_edit_right_and_next_editor_sees_save(service):
    store, coordinator = service
    lease = coordinator.acquire(A, "Mac")
    with pytest.raises(Busy):
        coordinator.acquire(B, "lab")
    independent = coordinator.acquire(C, "lab")
    assert coordinator.abandon(independent)
    assert coordinator.save_and_release(lease, op(), b"edited") == 2
    next_lease = coordinator.acquire(B, "lab")
    assert (next_lease.base_version, next_lease.data) == (2, b"edited")


def test_simultaneous_clients_only_one_can_acquire(service):
    _, coordinator = service
    gate = Barrier(2)
    def attempt(name):
        gate.wait()
        try:
            return coordinator.acquire(A, name)
        except Busy:
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, ["Mac", "lab"]))
    assert sum(r is not None for r in results) == 1


def test_lost_save_response_requires_same_operation_and_keeps_lease(service, monkeypatch):
    store, coordinator = service
    lease = coordinator.acquire(A, "Mac")
    operation = op()
    real = store.save
    def lost(*args):
        real(*args)
        raise TimeoutError("simulated lost response")
    monkeypatch.setattr(store, "save", lost)
    with pytest.raises(TimeoutError):
        coordinator.save_and_release(lease, operation, b"edited")
    assert not coordinator.abandon(lease)
    with pytest.raises(Busy):
        coordinator.acquire(B, "lab")
    with pytest.raises(Conflict):
        coordinator.save_and_release(lease, op(), b"different")
    monkeypatch.setattr(store, "save", real)
    restarted = Coordinator(coordinator.path, store)
    assert restarted.save_and_release(lease, operation, b"edited") == 2
    assert restarted.save_and_release(lease, operation, b"edited") == 2
    assert store.read("file-1").version == 2
    assert restarted.acquire(B, "lab").data == b"edited"


def test_unconfirmed_save_does_not_handoff(service, monkeypatch):
    store, coordinator = service
    lease = coordinator.acquire(A, "Mac")
    operation = op()
    monkeypatch.setattr(store, "confirmed", lambda *args: False)
    with pytest.raises(Uncertain):
        coordinator.save_and_release(lease, operation, b"edited")
    with pytest.raises(Busy):
        coordinator.acquire(A, "lab")


def test_outside_version_change_is_not_overwritten(service):
    store, coordinator = service
    lease = coordinator.acquire(A, "Mac")
    store.save(lease.object_id, 1, op(), b"outside edit")
    with pytest.raises(Conflict):
        coordinator.save_and_release(lease, op(), b"stale edit")
    assert store.read(lease.object_id).data == b"outside edit"
    with pytest.raises(Busy):
        coordinator.acquire(A, "lab")


def test_stale_or_wrong_ticket_cannot_release_or_write(service):
    store, coordinator = service
    lease = coordinator.acquire(A, "Mac")
    assert not coordinator.abandon(replace(lease, ticket=op()))
    assert coordinator.abandon(lease)
    current = coordinator.acquire(B, "lab")
    with pytest.raises(Conflict):
        coordinator.save_and_release(lease, op(), b"stale")
    assert not coordinator.abandon(lease)
    assert coordinator.abandon(current)
    assert store.read("file-1").data == b"initial"


@pytest.mark.parametrize("name", ["file:///tmp/a", "resource://research/../a",
    "resource://research/a//b", "resource://research/a%2fb", "resource://research/a#b",
    "resource://research/a\\b", "resource://research/"])
def test_ambiguous_names_refused(name):
    with pytest.raises(ValueError):
        resource_name(name)


def test_unknown_alias_refused(service):
    _, coordinator = service
    with pytest.raises(ValueError):
        coordinator.acquire("resource://research/missing", "Mac")
