"""Isolated synthetic MCP persistence and process-exit fault injection."""
import base64
from pathlib import Path
import os
import json
import subprocess
import sys
import uuid
from dataclasses import asdict

import pytest
from experiments.shared_workspace.coordinator import transaction, Busy, Uncertain, Conflict
from experiments.shared_workspace.drive_conditional import Editor, ConditionalDrive, Lease

A = "resource://fixture/a.txt"
B = "resource://fixture/alias.txt"
MIME = "text/plain"
FILE = "file-1"
DATA = b"edited after crash"
class Catalog:
    def resolve(self, resource):
        assert resource in (A,B)
        return {"id":FILE,"mimeType":MIME}

class Provider:
    def __init__(self, root, fault=""):
        self.db = root/"mock-provider.sqlite"
        self.fault = fault
        with transaction(self.db) as db:
            db.execute("CREATE TABLE IF NOT EXISTS versions (n INTEGER PRIMARY KEY, data BLOB NOT NULL)")
            db.execute("INSERT OR IGNORE INTO versions VALUES (1,?)",(b"initial",))
    def current(self):
        with transaction(self.db) as db:
            row=db.execute("SELECT n,data FROM versions ORDER BY n DESC LIMIT 1").fetchone()
            return row["n"],row["data"]
    def __call__(self, name, args):
        assert args["fileId"]==FILE
        if name == "get_file_metadata":
            n,data=self.current()
            return dict(id=FILE,mimeType=MIME,etag=f"opaque-{n}",fileSize=str(len(data)),trashed=False,readOnly=False,capabilities={"canEdit":True})
        if name == "download_file_content":
            if "revisionId" in args:
                n=int(args["revisionId"].split("-")[-1])
                with transaction(self.db) as db:
                    data=db.execute("SELECT data FROM versions WHERE n=?",(n,)).fetchone()[0]
            else:
                _,data=self.current()
            return dict(id=FILE,mimeType=MIME,content=base64.b64encode(data).decode())
        assert name=="upload_file_revision"
        assert set(args)=={"fileId","etag","contentMimeType","base64Content"}
        if self.fault=="before-provider-commit":
            os._exit(71)
        with transaction(self.db) as db:
            n=db.execute("SELECT MAX(n) FROM versions").fetchone()[0]
            if args["etag"]!=f"opaque-{n}":
                raise Conflict("FAILED_PRECONDITION")
            n+=1
            db.execute("INSERT INTO versions VALUES (?,?)",(n,base64.b64decode(args["base64Content"],validate=True)))
        if self.fault=="after-provider-commit":
            os._exit(72)
        return dict(id=f"rev-{n}",fileEtag=f"opaque-{n}",mimeType=MIME)

class FaultDrive(ConditionalDrive):
    def __init__(self,provider,fault):
        super().__init__(provider)
        self.fault=fault
    def confirm(self,*args):
        if self.fault=="after-receipt":
            os._exit(73)
        return super().confirm(*args)

def editor(root,fault=""):
    provider=Provider(root,fault)
    return provider, Editor(root/"authority.sqlite",Catalog(),FaultDrive(provider,fault))

def child(root,fault):
    _,ed=editor(root,fault)
    payload=json.loads((root/"lease.json").read_text())
    lease=Lease(**payload["lease"], data=base64.b64decode(payload["data"]))
    ed.save_and_release(lease,payload["operation"],DATA)
    if fault=="after-final-commit":
        os._exit(74)
    raise AssertionError("fault not reached")

@pytest.mark.parametrize(("fault", "i"), [
    ("before-provider-commit", 71),
    ("after-provider-commit", 72),
    ("after-receipt", 73),
    ("after-final-commit", 74),
])
def test_process_exit_preserves_single_save_and_edit_authority(tmp_path, fault, i):
    case=tmp_path / fault
    case.mkdir()
    provider,ed=editor(case)
    lease=ed.acquire(A,"Mac")
    operation=uuid.uuid4().hex
    attrs=asdict(lease)
    raw=attrs.pop("data")
    (case/"lease.json").write_text(json.dumps({"lease":attrs,"data":base64.b64encode(raw).decode(),"operation":operation}))
    project = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE")}
    env["PYTHONPATH"] = str(project)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "child", str(case), fault],
        cwd=project, env=env, timeout=30, capture_output=True,
    )
    assert proc.returncode==i,(fault,proc.returncode,proc.stderr.decode())
    provider,restarted=editor(case)
    with transaction(restarted.path) as db:
        state=db.execute("SELECT operation,revision,saved_etag FROM drive_leases WHERE file_id=?",(FILE,)).fetchone()
        done=db.execute("SELECT COUNT(*) FROM drive_completed").fetchone()[0]
    if i in (71,72):
        assert state and state["operation"]==operation and state["revision"] is None and state["saved_etag"] is None and done==0
        with pytest.raises(Uncertain):
            restarted.save_and_release(lease,operation,DATA)
        with pytest.raises(Busy):
            restarted.acquire(B,"lab")
        assert not restarted.abandon(lease)
        assert provider.current()==((1,b"initial") if i==71 else (2,DATA))
    else:
        if i==73:
            assert state and state["operation"]==operation and state["revision"]=="rev-2" and done==0
        else:
            assert state is None and done==1
        assert restarted.save_and_release(lease,operation,DATA)=="rev-2"
        assert restarted.save_and_release(lease,operation,DATA)=="rev-2"
        assert restarted.acquire(B,"lab").data==DATA
        assert provider.current()==(2,DATA)

if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "child":
        raise SystemExit("fixture child only")
    child(Path(sys.argv[2]), sys.argv[3])
