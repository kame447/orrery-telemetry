"""Conditional revision storage for an explicitly authorized Drive MCP client.

The official upload_file_revision etag is opaque. An injected callable sends
only the documented tools. No credential handling, HTTP server, implicit
authorization, unconditional upload fallback or real Drive access is included.
"""
from base64 import b64decode, b64encode
from dataclasses import dataclass
from pathlib import Path
import re
import uuid

from .coordinator import Busy, Conflict, Uncertain, digest, transaction
from .drive_catalog import MAX_BYTES, Unverified, is_blob, parent_of, resource_name, valid_id


def opaque(value):
    return isinstance(value, str) and 0 < len(value) <= 2048 and value.isprintable()


@dataclass(frozen=True)
class Blob:
    file_id: str
    mime: str
    etag: str
    size: int


@dataclass(frozen=True)
class Lease:
    file_id: str
    resource: str
    client: str
    ticket: str
    etag: str
    mime: str
    data: bytes


class ConditionalDrive:
    """Read and save proofs over the official MCP tool contract."""
    def __init__(self, call):
        self.call = call

    def metadata(self, file_id, mime):
        if not valid_id(file_id):
            raise Unverified("invalid file ID")
        row = self.call("get_file_metadata", {
            "fileId": file_id, "excludeContentSnippets": True})
        if (not isinstance(row, dict) or row.get("id") != file_id
                or row.get("mimeType") != mime or not is_blob({"mimeType": mime})
                or row.get("trashed") is not False or row.get("readOnly") is not False
                or not isinstance(row.get("capabilities"), dict)
                or row["capabilities"].get("canEdit") is not True
                or not opaque(row.get("etag"))
                or not isinstance(row.get("fileSize"), str)
                or not re.fullmatch(r"0|[1-9][0-9]{0,19}", row["fileSize"])
                or int(row["fileSize"]) > MAX_BYTES):
            raise Unverified("conditional metadata unavailable")
        return Blob(file_id, mime, row["etag"], int(row["fileSize"]))

    def download(self, blob, revision=None):
        args = {"fileId": blob.file_id}
        if revision is not None:
            if not opaque(revision):
                raise Unverified("invalid revision")
            args["revisionId"] = revision
        row = self.call("download_file_content", args)
        if (not isinstance(row, dict) or row.get("id") != blob.file_id
                or row.get("mimeType") != blob.mime
                or not isinstance(row.get("content"), str)
                or len(row["content"]) > 4 * ((MAX_BYTES+2)//3)):
            raise Unverified("download evidence unavailable")
        data = b64decode(row["content"], validate=True)
        if len(data) != blob.size:
            raise Unverified("download length differs")
        return data

    def read(self, file_id, mime):
        before = self.metadata(file_id, mime)
        data = self.download(before)
        if self.metadata(file_id, mime) != before:
            raise Unverified("file changed while reading")
        return before, data

    def validate_upload(self, lease):
        if self.metadata(lease.file_id, lease.mime).etag != lease.etag:
            raise Conflict("canonical version changed")

    def upload(self, lease, data):
        if len(data) > MAX_BYTES:
            raise ValueError("file exceeds experiment size bound")
        # Pass the exact provider-returned etag, never omit or reconstruct it.
        row = self.call("upload_file_revision", {
            "fileId": lease.file_id, "contentMimeType": lease.mime,
            "base64Content": b64encode(data).decode("ascii"), "etag": lease.etag})
        if (not isinstance(row, dict) or not opaque(row.get("id"))
                or not opaque(row.get("fileEtag")) or row["fileEtag"] == lease.etag
                or row.get("mimeType") != lease.mime):
            raise Uncertain("provider did not return a usable receipt")
        return row["id"], row["fileEtag"]

    def confirm(self, file_id, mime, revision, etag, data):
        current = self.metadata(file_id, mime)
        if current.etag != etag or current.size != len(data):
            return False
        expected = digest(data)
        return (digest(self.download(current, revision)) == expected
                and digest(self.download(current)) == expected
                and self.metadata(file_id, mime) == current)


class PrivateHeadDrive(ConditionalDrive):
    """Prove the receipt through the current private blob, not a retained revision."""

    def __init__(self, call, read_private_head):
        super().__init__(call)
        self.read_private_head = read_private_head

    def _head(self, file_id, mime):
        row = self.read_private_head(file_id)
        if (not isinstance(row, dict) or row.get("id") != file_id
                or row.get("mimeType") != mime or row.get("trashed") is not False
                or row.get("ownedByMe") is not True or row.get("shared") is not False
                or row.get("driveId") is not None or not opaque(row.get("headRevisionId"))):
            raise Unverified("private Drive head metadata unavailable")
        try:
            return row["headRevisionId"], parent_of(row)
        except Unverified as exc:
            raise Unverified("private Drive parent metadata unavailable") from exc

    def validate_upload(self, lease):
        self._head(lease.file_id, lease.mime)
        super().validate_upload(lease)

    def confirm(self, file_id, mime, revision, etag, data):
        current = self.metadata(file_id, mime)
        if current.etag != etag or current.size != len(data):
            return False
        head = self._head(file_id, mime)
        return (head[0] == revision
                and digest(self.download(current)) == digest(data)
                and self.metadata(file_id, mime) == current
                and self._head(file_id, mime) == head)


class Editor:
    """Separate durable edit rights for Drive; no integer version assumptions.

    Catalog is the existing read-only root/path resolver. The trusted operator
    supplies the same authorized Drive account to both adapters.
    """
    def __init__(self, database, catalog, drive):
        self.path, self.catalog, self.drive = Path(database), catalog, drive
        with transaction(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS drive_leases (
                file_id TEXT PRIMARY KEY, resource TEXT NOT NULL, client TEXT NOT NULL,
                ticket TEXT UNIQUE NOT NULL, etag TEXT NOT NULL, mime TEXT NOT NULL,
                operation TEXT UNIQUE, checksum TEXT, revision TEXT, saved_etag TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS drive_completed (
                operation TEXT PRIMARY KEY, file_id TEXT NOT NULL, resource TEXT NOT NULL,
                client TEXT NOT NULL, ticket TEXT NOT NULL, base_etag TEXT NOT NULL,
                mime TEXT NOT NULL, checksum TEXT NOT NULL, revision TEXT NOT NULL,
                saved_etag TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS drive_completed_by_file ON drive_completed(file_id)")

    def _resolve(self, resource):
        row = self.catalog.resolve(resource_name(resource))
        if not valid_id(row["id"]) or not is_blob(row):
            raise Unverified("expected a regular file within the share")
        return row["id"], row["mimeType"]

    @staticmethod
    def _handoff(db, file_id):
        # Completed receipts are append-only. Detect any intervening local
        # handoff while we read outside SQLite's write transaction.
        return db.execute("SELECT COALESCE(MAX(rowid),0) FROM drive_completed WHERE file_id=?",
                          (file_id,)).fetchone()[0]

    def acquire(self, resource, client):
        if not isinstance(client, str) or not client or len(client) > 128:
            raise ValueError("client label required")
        file_id, mime = self._resolve(resource)
        with transaction(self.path) as db:
            if db.execute("SELECT 1 FROM drive_leases WHERE file_id=?", (file_id,)).fetchone():
                raise Busy("file has an editor")
            generation = self._handoff(db, file_id)
        # Remote latency must not hold the global SQLite write lock.
        blob, data = self.drive.read(file_id, mime)
        if self._resolve(resource) != (file_id, mime):
            raise Unverified("path changed before acquisition")
        with transaction(self.path) as db:
            if db.execute("SELECT 1 FROM drive_leases WHERE file_id=?", (file_id,)).fetchone():
                raise Busy("file has an editor")
            if self._handoff(db, file_id) != generation:
                raise Busy("file changed hands while reading; retry acquisition")
            ticket = uuid.uuid4().hex
            db.execute("INSERT INTO drive_leases VALUES (?,?,?,?,?,?,NULL,NULL,NULL,NULL)",
                       (file_id, resource, client, ticket, blob.etag, mime))
            return Lease(file_id, resource, client, ticket, blob.etag, mime, data)

    def abandon(self, lease):
        with transaction(self.path) as db:
            return db.execute("""DELETE FROM drive_leases WHERE file_id=? AND resource=?
                AND client=? AND ticket=? AND etag=? AND mime=? AND operation IS NULL""",
                self._identity(lease)).rowcount == 1

    @staticmethod
    def _identity(lease):
        return (lease.file_id, lease.resource, lease.client, lease.ticket, lease.etag, lease.mime)

    @staticmethod
    def _save_state(db, lease, operation, checksum, identity):
        done = db.execute("SELECT * FROM drive_completed WHERE operation=?", (operation,)).fetchone()
        if done:
            if tuple(done[k] for k in ("file_id","resource","client","ticket","base_etag","mime","checksum")) != (*identity,checksum):
                raise Conflict("operation reused with different input")
            return "complete", done["revision"]
        row = db.execute("SELECT * FROM drive_leases WHERE file_id=?", (lease.file_id,)).fetchone()
        if not row or tuple(row[k] for k in ("file_id","resource","client","ticket","etag","mime")) != identity:
            raise Conflict("not the current editor")
        if row["operation"] is not None:
            if (row["operation"],row["checksum"]) != (operation,checksum):
                raise Conflict("another save requires resolution")
            if row["revision"] is None or row["saved_etag"] is None:
                # Sending may already have succeeded. Never guess a receipt,
                # release the lock, or replay even a matching upload.
                raise Uncertain("upload outcome unknown; operator reconciliation required")
            return "confirm", (row["revision"],row["saved_etag"])
        if db.execute("SELECT 1 FROM drive_leases WHERE operation=?", (operation,)).fetchone():
            raise Conflict("operation already reserved")
        return "precheck", None

    def save_and_release(self, lease, operation, data):
        if not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation):
            raise ValueError("stable operation UUID required")
        checksum = digest(data)
        if len(data) > MAX_BYTES:
            raise ValueError("file exceeds experiment size bound")
        identity = self._identity(lease)
        with transaction(self.path) as db:
            phase, receipt = self._save_state(db,lease,operation,checksum,identity)
        if phase == "complete":
            return receipt
        if phase == "precheck":
            # Perform only remote reads outside the database write lock.
            # Before dispatch, recheck the exact lease and operation and make
            # the write intent durable. The provider etag handles later races.
            if self._resolve(lease.resource) != (lease.file_id,lease.mime):
                raise Conflict("resource mapping changed")
            self.drive.validate_upload(lease)
            with transaction(self.path) as db:
                phase, receipt = self._save_state(db,lease,operation,checksum,identity)
                if phase == "complete":
                    return receipt
                if phase == "precheck":
                    db.execute("UPDATE drive_leases SET operation=?,checksum=? WHERE ticket=?",
                               (operation,checksum,lease.ticket))
        if receipt is None:
            # The exact write intent is durable before dispatch. Exceptions
            # leave the lease occupied; no unconditional fallback.
            receipt = self.drive.upload(lease,data)
            with transaction(self.path) as db:
                updated = db.execute("""UPDATE drive_leases SET revision=?,saved_etag=?
                    WHERE ticket=? AND operation=? AND checksum=? AND revision IS NULL""",
                    (*receipt,lease.ticket,operation,checksum)).rowcount
                if updated != 1:
                    raise Uncertain("cannot persist upload receipt")
        revision, saved_etag = receipt
        if (self._resolve(lease.resource) != (lease.file_id,lease.mime)
                or not self.drive.confirm(lease.file_id,lease.mime,revision,saved_etag,data)):
            raise Uncertain("canonical save not confirmed")
        with transaction(self.path) as db:
            done = db.execute("SELECT * FROM drive_completed WHERE operation=?", (operation,)).fetchone()
            if done:
                if tuple(done[k] for k in ("file_id","resource","client","ticket","base_etag","mime","checksum","revision","saved_etag")) != (*identity,checksum,*receipt):
                    raise Conflict("operation receipt differs")
                return done["revision"]
            deleted = db.execute("""DELETE FROM drive_leases WHERE file_id=? AND resource=?
                AND client=? AND ticket=? AND etag=? AND mime=? AND operation=?
                AND checksum=? AND revision=? AND saved_etag=?""",
                (*identity,operation,checksum,*receipt)).rowcount
            if deleted != 1:
                raise Uncertain("edit authority changed")
            db.execute("INSERT INTO drive_completed VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (operation,*identity,checksum,*receipt))
            return revision
