from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import uuid

import pytest

from coordinator import Busy, Conflict, Uncertain
from drive_catalog import Unverified
from drive_conditional import ConditionalDrive, Editor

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
                        fileSize=str(len(self.data)),trashed=False,readOnly=False) | self.bad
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
