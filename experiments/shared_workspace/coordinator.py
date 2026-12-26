"""Local synthetic-file experiment for shared editing (#1069).

The storage and edit authority are separate databases. No Drive, network,
research files, filesystem path mapping, credentials or remote API are used.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import uuid


class Busy(RuntimeError):
    pass


class Conflict(RuntimeError):
    pass


class Uncertain(RuntimeError):
    pass


def digest(data):
    if not isinstance(data, bytes):
        raise ValueError("bytes required")
    return sha256(data).hexdigest()


def resource_name(value):
    if not isinstance(value, str) or not value.startswith("resource://"):
        raise ValueError("expected resource://share/relative-name")
    share, slash, path = value[11:].partition("/")
    if (not slash or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", share)
            or len(path) > 2048 or any(part in ("", ".", "..") for part in path.split("/"))
            or any(not c.isprintable() or c in "\\%?#" for c in path)):
        raise ValueError("ambiguous resource name")
    return value


@contextmanager
def transaction(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


@dataclass(frozen=True)
class Snapshot:
    object_id: str
    version: int
    data: bytes


@dataclass(frozen=True)
class Lease:
    object_id: str
    ticket: str
    client: str
    base_version: int
    data: bytes


class MockStore:
    """Synthetic canonical objects and versioned, idempotent saves."""
    def __init__(self, path):
        self.path = Path(path)
        with transaction(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS objects (id TEXT PRIMARY KEY, version INTEGER NOT NULL, data BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS aliases (name TEXT PRIMARY KEY, object_id TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                operation TEXT PRIMARY KEY, object_id TEXT NOT NULL, base INTEGER NOT NULL,
                version INTEGER NOT NULL, digest TEXT NOT NULL)""")

    def seed(self, object_id, data, names):
        digest(data)
        with transaction(self.path) as db:
            db.execute("INSERT INTO objects VALUES (?,1,?)", (object_id, data))
            for name in names:
                db.execute("INSERT INTO aliases VALUES (?,?)", (resource_name(name), object_id))

    def resolve(self, name):
        with transaction(self.path) as db:
            row = db.execute("SELECT object_id FROM aliases WHERE name=?",
                             (resource_name(name),)).fetchone()
            if row is None:
                raise ValueError("unknown resource")
            return row["object_id"]

    def read(self, object_id):
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM objects WHERE id=?", (object_id,)).fetchone()
            if row is None:
                raise ValueError("unknown object")
            return Snapshot(row["id"], row["version"], row["data"])

    def save(self, object_id, base, operation, data):
        checksum = digest(data)
        with transaction(self.path) as db:
            old = db.execute("SELECT * FROM receipts WHERE operation=?", (operation,)).fetchone()
            if old:
                if (old["object_id"], old["base"], old["digest"]) != (object_id, base, checksum):
                    raise Conflict("operation identifier reused with different input")
                return old["version"]
            changed = db.execute("UPDATE objects SET version=version+1, data=? WHERE id=? AND version=?",
                                 (data, object_id, base)).rowcount
            if changed != 1:
                raise Conflict("canonical version changed")
            db.execute("INSERT INTO receipts VALUES (?,?,?,?,?)",
                       (operation, object_id, base, base+1, checksum))
            return base + 1

    def confirmed(self, object_id, base, operation, data):
        checksum = digest(data)
        with transaction(self.path) as db:
            saved = db.execute("SELECT * FROM receipts WHERE operation=?", (operation,)).fetchone()
            current = db.execute("SELECT version,data FROM objects WHERE id=?", (object_id,)).fetchone()
            return bool(saved and current
                        and (saved["object_id"], saved["base"], saved["version"], saved["digest"])
                            == (object_id, base, base+1, checksum)
                        and current["version"] == base+1 and digest(current["data"]) == checksum)


class Coordinator:
    """Local stand-in for the external service, with one lock per object ID."""
    def __init__(self, path, store):
        self.path, self.store = Path(path), store
        with transaction(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS leases (
                object_id TEXT PRIMARY KEY, ticket TEXT NOT NULL UNIQUE,
                client TEXT NOT NULL, base INTEGER NOT NULL,
                operation TEXT UNIQUE, digest TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS completed (
                operation TEXT PRIMARY KEY, object_id TEXT NOT NULL,
                ticket TEXT NOT NULL, client TEXT NOT NULL, digest TEXT NOT NULL,
                version INTEGER NOT NULL)""")

    def acquire(self, resource, client):
        if not isinstance(client, str) or not client or len(client)>128:
            raise ValueError("client label required")
        object_id = self.store.resolve(resource)
        with transaction(self.path) as db:
            if db.execute("SELECT 1 FROM leases WHERE object_id=?", (object_id,)).fetchone():
                raise Busy("object has an editor")
            snapshot = self.store.read(object_id)
            ticket = uuid.uuid4().hex
            db.execute("INSERT INTO leases VALUES (?,?,?,?,NULL,NULL)",
                       (object_id, ticket, client, snapshot.version))
            return Lease(object_id, ticket, client, snapshot.version, snapshot.data)

    def abandon(self, lease):
        with transaction(self.path) as db:
            return db.execute("""DELETE FROM leases WHERE object_id=? AND ticket=?
                AND client=? AND base=? AND operation IS NULL""",
                (lease.object_id, lease.ticket, lease.client, lease.base_version)).rowcount == 1

    def save_and_release(self, lease, operation, data):
        if not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation):
            raise ValueError("use a stable operation UUID")
        checksum = digest(data)
        with transaction(self.path) as db:
            old = db.execute("SELECT * FROM completed WHERE operation=?", (operation,)).fetchone()
            if old:
                if (old["object_id"], old["ticket"], old["client"], old["digest"], old["version"]) != (
                        lease.object_id, lease.ticket, lease.client, checksum, lease.base_version+1):
                    raise Conflict("operation identifier reused with different input")
                return old["version"]
            row = db.execute("SELECT * FROM leases WHERE object_id=?", (lease.object_id,)).fetchone()
            if not row or (row["ticket"], row["client"], row["base"]) != (
                    lease.ticket, lease.client, lease.base_version):
                raise Conflict("not the current editor")
            if row["operation"] and (row["operation"], row["digest"]) != (operation, checksum):
                raise Conflict("another save is pending verification")
            # Reserve the exact operation durably before calling storage.
            db.execute("UPDATE leases SET operation=?, digest=? WHERE ticket=?",
                       (operation, checksum, lease.ticket))
        # A raised exception or unconfirmed save leaves the lease in place.
        self.store.save(lease.object_id, lease.base_version, operation, data)
        if not self.store.confirmed(lease.object_id, lease.base_version, operation, data):
            raise Uncertain("canonical save is not confirmed")
        with transaction(self.path) as db:
            old = db.execute("SELECT * FROM completed WHERE operation=?", (operation,)).fetchone()
            if old:
                if (old["object_id"], old["ticket"], old["client"], old["digest"], old["version"]) != (
                        lease.object_id, lease.ticket, lease.client, checksum, lease.base_version+1):
                    raise Conflict("operation identifier reused with different input")
                return old["version"]
            changed = db.execute("""DELETE FROM leases WHERE object_id=? AND ticket=?
                AND client=? AND base=? AND operation=? AND digest=?""",
                (lease.object_id, lease.ticket, lease.client, lease.base_version,
                 operation, checksum)).rowcount
            if changed != 1:
                raise Uncertain("editor changed before confirmation")
            version = lease.base_version+1
            db.execute("INSERT INTO completed VALUES (?,?,?,?,?,?)",
                       (operation, lease.object_id, lease.ticket, lease.client, checksum, version))
            return version
