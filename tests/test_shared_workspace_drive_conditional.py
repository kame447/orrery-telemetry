from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event
import uuid

import pytest

from experiments.shared_workspace.coordinator import Busy, Conflict, Uncertain
from experiments.shared_workspace.drive_catalog import Unverified
from experiments.shared_workspace.drive_conditional import ConditionalDrive, Editor

A = "resource://fixture/a.txt"
B = "resource://fixture/alias.txt"
MIME = "text/plain"


class Catalog:
    def __init__(self):
        self.files = {A:"file-1",B:"file-1"}
    def resolve(self, resource):
        return {"id":self.files[resource],"mimeType":MIME}


class Provider:
    """Fixture implementing the documented MCP fields, not a live provider."""
    def __init__(self):
        self.data = b"initial"
        self.etag = '"opaque ETag/one=="'
        self.rev = "opaque-rev-A"
        self.history = {self.rev:self.data}
        self.calls = []
        self.uploads = 0
        self.fail = None
        self.bad = {}
    def __call__(self, name, args):
        self.calls.append((name,dict(args)))
        if name == "get_file_metadata":
            return dict(id=args["fileId"],mimeType=MIME,etag=self.etag,
                        fileSize=str(len(self.data)),trashed=False,readOnly=False,
                        capabilities={'canEdit':True}) | self.bad
        if name == "download_file_content":
            if self.fail == "confirm" and self.uploads:
                raise TimeoutError("fixture readback interruption")
            data = self.history[args["revisionId"]] if "revisionId" in args else self.data
            return dict(id=args["fileId"],mimeType=MIME,content=b64encode(data).decode())
        assert name == "upload_file_revision" and set(args) == {
            "fileId","etag","contentMimeType","base64Content"}
        if self.fail == "race":
            self.etag = "external-race"
        if args["etag"] != self.etag:
            raise Conflict("fixture FAILED_PRECONDITION")
        self.uploads += 1
        self.data = b64decode(args["base64Content"])
        self.etag = '"opaque next ETag!"'
        self.rev = "opaque-rev-B"
        self.history[self.rev] = self.data
        if self.fail == "lost":
            raise TimeoutError("fixture lost upload response")
        return dict(id=self.rev,fileEtag=self.etag,mimeType=MIME)


@pytest.fixture
def rig(tmp_path):
    provider,catalog = Provider(),Catalog()
    editor = Editor(tmp_path/"authority.sqlite",catalog,ConditionalDrive(provider))
    return provider,catalog,editor


def op():
    return uuid.uuid4().hex


def test_alias_exclusion_and_exact_etag_save(rig):
    provider,_,editor = rig
    lease = editor.acquire(A,"Mac")
    original = provider.etag
    with pytest.raises(Busy):
        editor.acquire(B,"lab")
    operation = op()
    assert editor.save_and_release(lease,operation,b"edited") == provider.rev
    assert [args["etag"] for name,args in provider.calls if name == "upload_file_revision"] == [original]
    assert editor.save_and_release(lease,operation,b"edited") == provider.rev
    assert provider.uploads == 1
    assert editor.acquire(B,"lab").data == b"edited"


def test_concurrent_clients_only_one_acquires(rig):
    _,_,editor = rig
    barrier = Barrier(2)
    def attempt(client):
        barrier.wait()
        try:
            return editor.acquire(A,client)
        except Busy:
            return None
    with ThreadPoolExecutor(2) as pool:
        assert sum(x is not None for x in pool.map(attempt,["Mac","lab"])) == 1


@pytest.mark.parametrize("bad", [
    {"etag":None}, {"etag":""}, {"trashed":True}, {"readOnly":True},
    {"fileSize":"999999999"}, {"id":"wrong"}, {"mimeType":"other"},
    {"readOnly":None}, {"capabilities":None}, {"capabilities":{}},
    {"capabilities":{"canEdit":False}}, {"capabilities":{"canEdit":1}},
])
def test_missing_proof_never_writes(rig,bad):
    provider,_,editor = rig
    provider.bad = bad
    with pytest.raises(Unverified):
        editor.acquire(A,"Mac")
    assert provider.uploads == 0


def test_external_change_is_refused_before_upload(rig):
    provider,_,editor = rig
    lease = editor.acquire(A,"Mac")
    provider.etag = "outside edit"
    with pytest.raises(Conflict):
        editor.save_and_release(lease,op(),b"stale")
    assert provider.uploads == 0
    assert editor.abandon(lease)


def test_provider_cas_refuses_race_after_precheck(rig):
    provider,_,editor = rig
    lease = editor.acquire(A,"Mac")
    provider.fail = "race"
    with pytest.raises(Conflict):
        editor.save_and_release(lease,op(),b"stale")
    assert provider.uploads == 0
    assert not editor.abandon(lease)


def test_lost_upload_response_is_never_replayed_or_released(rig):
    provider,catalog,editor = rig
    lease = editor.acquire(A,"Mac")
    operation = op()
    provider.fail = "lost"
    with pytest.raises(TimeoutError):
        editor.save_and_release(lease,operation,b"edited")
    provider.fail = None
    restarted = Editor(editor.path,catalog,ConditionalDrive(provider))
    with pytest.raises(Uncertain):
        restarted.save_and_release(lease,operation,b"edited")
    with pytest.raises(Busy):
        restarted.acquire(B,"lab")
    assert not restarted.abandon(lease)
    assert provider.uploads == 1


def test_saved_receipt_can_recheck_without_reupload(rig):
    provider,catalog,editor = rig
    lease = editor.acquire(A,"Mac")
    operation = op()
    provider.fail = "confirm"
    with pytest.raises(TimeoutError):
        editor.save_and_release(lease,operation,b"edited")
    provider.fail = None
    restarted = Editor(editor.path,catalog,ConditionalDrive(provider))
    assert restarted.save_and_release(lease,operation,b"edited") == provider.rev
    assert provider.uploads == 1
    assert restarted.acquire(B,"lab").data == b"edited"


def test_external_change_after_receipt_keeps_lock(rig):
    provider,_,editor = rig
    lease = editor.acquire(A,"Mac")
    operation = op()
    provider.fail = "confirm"
    with pytest.raises(TimeoutError):
        editor.save_and_release(lease,operation,b"edited")
    provider.fail = None
    provider.etag = "external newer"
    with pytest.raises(Uncertain):
        editor.save_and_release(lease,operation,b"edited")
    with pytest.raises(Busy):
        editor.acquire(A,"lab")


def test_changed_mapping_or_stale_ticket_cannot_write(rig):
    provider,catalog,editor = rig
    lease = editor.acquire(A,"Mac")
    with pytest.raises(Conflict):
        editor.save_and_release(replace(lease,ticket=op()),op(),b"edited")
    catalog.files[A] = "file-2"
    with pytest.raises(Conflict):
        editor.save_and_release(lease,op(),b"edited")
    assert provider.uploads == 0


C = "resource://fixture/other.txt"


def test_slow_read_does_not_hold_database_lock_for_another_file(rig, monkeypatch):
    _,catalog,editor = rig
    catalog.files[C] = "file-2"
    entered, release = Event(), Event()
    original = editor.drive.read
    def read(file_id, mime):
        if file_id == "file-1":
            entered.set()
            assert release.wait(3)
        return original(file_id, mime)
    monkeypatch.setattr(editor.drive, "read", read)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(editor.acquire,A,"Mac")
        try:
            assert entered.wait(2)
            second = pool.submit(editor.acquire,C,"lab")
            assert second.result(timeout=1).file_id == "file-2"
        finally:
            release.set()
        assert first.result(timeout=3).file_id == "file-1"


def test_intervening_completed_handoff_rejects_stale_acquisition(rig, monkeypatch):
    provider,catalog,editor = rig
    entered, release = Event(), Event()
    first_read = True
    original = editor.drive.read
    def read(file_id, mime):
        nonlocal first_read
        value = original(file_id,mime)
        if first_read:
            first_read = False
            entered.set()
            assert release.wait(3)
        return value
    monkeypatch.setattr(editor.drive,"read",read)
    # Separate Editor uses the same authority database.
    other = Editor(editor.path,catalog,ConditionalDrive(provider))
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(editor.acquire,A,"Mac")
        try:
            assert entered.wait(2)
            lease = pool.submit(other.acquire,B,"lab").result(timeout=1)
            assert pool.submit(other.save_and_release,lease,op(),b"new").result(timeout=1) == provider.rev
        finally:
            release.set()
        with pytest.raises(Busy, match="changed hands"):
            slow.result(timeout=3)
    assert editor.acquire(A,"Mac").data == b"new"


def test_save_precheck_does_not_block_other_file_or_override_new_lease(rig, monkeypatch):
    _,catalog,editor = rig
    catalog.files[C] = "file-2"
    lease = editor.acquire(A,"Mac")
    entered, release = Event(), Event()
    original = editor.drive.metadata
    def metadata(file_id, mime):
        if file_id == "file-1":
            entered.set()
            assert release.wait(3)
        return original(file_id,mime)
    monkeypatch.setattr(editor.drive,"metadata",metadata)
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(editor.save_and_release,lease,op(),b"stale")
        try:
            assert entered.wait(2)
            assert pool.submit(editor.acquire,C,"lab").result(timeout=1).file_id == "file-2"
            assert editor.abandon(lease)
        finally:
            release.set()
        with pytest.raises(Conflict,match="not the current editor"):
            saving.result(timeout=3)
    assert editor.acquire(A,"new").data == b"initial"


def test_two_concurrent_saves_of_same_ticket_cannot_duplicate_upload(rig,monkeypatch):
    provider,_,editor = rig
    lease = editor.acquire(A,"Mac")
    operation = op()
    entered, release = Event(), Event()
    original = editor.drive.upload
    def upload(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(editor.drive,"upload",upload)
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(editor.save_and_release,lease,operation,b"edited")
        try:
            assert entered.wait(2)
            with pytest.raises(Uncertain):
                pool.submit(editor.save_and_release,lease,operation,b"edited").result(timeout=1)
        finally:
            release.set()
        assert saving.result(timeout=3) == provider.rev
    assert editor.save_and_release(lease,operation,b"edited") == provider.rev
    assert provider.uploads == 1


@pytest.mark.parametrize("phase", ["upload", "confirm"])
def test_slow_save_only_blocks_the_same_file(rig, monkeypatch, phase):
    provider,catalog,editor = rig
    catalog.files[C] = "file-2"
    # Independent file contents, same edit authority.
    other = Editor(editor.path,catalog,ConditionalDrive(Provider()))
    lease = editor.acquire(A,"Mac")
    entered, release = Event(), Event()
    original = getattr(editor.drive,phase)
    def pause(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(editor.drive,phase,pause)
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(editor.save_and_release,lease,op(),b"first")
        try:
            assert entered.wait(2)
            with pytest.raises(Busy):
                pool.submit(other.acquire,B,"lab").result(timeout=1)
            second = pool.submit(other.acquire,C,"lab").result(timeout=1)
            pool.submit(other.save_and_release,second,op(),b"second").result(timeout=1)
            assert not saving.done()
        finally:
            release.set()
        assert saving.result(timeout=3) == provider.rev
    assert other.acquire(C,"next").data == b"second"
    assert editor.acquire(B,"next").data == b"first"


def test_reverse_order_acquisitions_return_busy_without_waiting_for_release(rig):
    _,catalog,editor = rig
    catalog.files[C] = "file-2"
    first = editor.acquire(A,"Mac")
    second = editor.acquire(C,"lab")
    ready = Barrier(2)
    def attempt(resource,client):
        ready.wait(timeout=2)
        return editor.acquire(resource,client)
    with ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(attempt,C,"Mac"),pool.submit(attempt,B,"lab")]
        try:
            for request in requests:
                with pytest.raises(Busy):
                    request.result(timeout=1)
        finally:
            assert editor.abandon(first)
            assert editor.abandon(second)
