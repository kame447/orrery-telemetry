"""Read-only Drive v3 metadata contract for the shared workspace experiment.

The client is injected. No OAuth, HTTP implementation, write, or live Drive
access is provided here. Only binary files below explicitly selected roots
are admitted. Unknown and ambiguous provider responses fail closed.
"""
from dataclasses import dataclass
from hashlib import sha256
import re

from .coordinator import resource_name

FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MAX_DEPTH = 64
MAX_PAGES = 100
MAX_BYTES = 5 * 1024 * 1024
FIELDS = (
    "id,name,mimeType,trashed,parents,version,headRevisionId,size,"
    "sha256Checksum,shortcutDetails(targetId,targetMimeType)"
)


class Unverified(ValueError):
    pass


def valid_id(value):
    return isinstance(value, str) and FILE_ID.fullmatch(value) is not None


def metadata(value, expected_id):
    if (not isinstance(value, dict) or value.get("id") != expected_id
            or not valid_id(expected_id) or value.get("trashed") is not False
            or not isinstance(value.get("name"), str)
            or not isinstance(value.get("mimeType"), str)):
        raise Unverified("file metadata is missing or invalid")
    return value


def parent_of(row):
    parents = row.get("parents")
    if (not isinstance(parents, list) or len(parents) != 1
            or not valid_id(parents[0])):
        raise Unverified("ambiguous parent")
    return parents[0]


def is_blob(row):
    kind = row["mimeType"]
    return bool(kind and "/" in kind and not kind.startswith("application/vnd.google-apps."))


@dataclass(frozen=True)
class Version:
    file_id: str
    generation: str
    revision: str
    size: int
    digest: str


def version(row):
    if not is_blob(row):
        raise Unverified("only stored binary files are supported")
    generation, revision, size, checksum = (
        row.get("version"), row.get("headRevisionId"), row.get("size"), row.get("sha256Checksum"))
    if (not isinstance(generation, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", generation)
            or not isinstance(revision, str) or not revision or len(revision) > 512
            or not isinstance(size, str) or not re.fullmatch(r"0|[1-9][0-9]{0,19}", size)
            or not isinstance(checksum, str) or not SHA256.fullmatch(checksum)
            or int(size) > MAX_BYTES):
        raise Unverified("no supported content proof")
    # Do not assume consecutive version values or interpret revision IDs.
    return Version(row["id"], generation, revision, int(size), checksum)


class Catalog:
    def __init__(self, client, roots):
        if not isinstance(roots, dict) or not roots or not all(
                isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name)
                and valid_id(file_id) for name, file_id in roots.items()):
            raise ValueError("explicit share-to-folder mapping required")
        self.client = client
        self.roots = dict(roots)

    def get(self, file_id):
        if not valid_id(file_id):
            raise Unverified("invalid file ID")
        return metadata(self.client.get_file(file_id, fields=FIELDS), file_id)

    def child(self, folder, name):
        token = None
        seen = set()
        matches = set()
        for _ in range(MAX_PAGES):
            page = self.client.list_children(folder, name, page_token=token, fields=FIELDS)
            if (not isinstance(page, dict) or page.get("incompleteSearch") is not False
                    or not isinstance(page.get("files"), list)):
                raise Unverified("incomplete directory listing")
            for row in page["files"]:
                if not isinstance(row, dict):
                    raise Unverified("invalid directory entry")
                row = metadata(row, row.get("id"))
                if row["name"] != name or parent_of(row) != folder:
                    raise Unverified("inconsistent directory entry")
                if row["id"] in matches:
                    raise Unverified("duplicated listing entry")
                matches.add(row["id"])
                if len(matches) > 1:
                    raise Unverified("duplicate name")
            token = page.get("nextPageToken")
            if not token:
                break
            if not isinstance(token, str) or token in seen:
                raise Unverified("invalid pagination")
            seen.add(token)
        else:
            raise Unverified("directory listing exceeded the page bound")
        if len(matches) != 1:
            raise Unverified("file name not found")
        row = self.get(next(iter(matches)))
        if row["name"] != name or parent_of(row) != folder:
            raise Unverified("file moved or renamed during lookup")
        return row

    def below_root(self, row, root):
        seen = {row["id"]}
        for _ in range(MAX_DEPTH):
            parent = parent_of(row)
            if parent == root:
                return
            if parent in seen:
                raise Unverified("cyclic ancestry")
            seen.add(parent)
            row = self.get(parent)
            if row["mimeType"] != FOLDER:
                raise Unverified("non-folder parent")
        raise Unverified("root membership is not established")

    def resolve(self, resource):
        resource_name(resource)
        share, _, path = resource[11:].partition("/")
        root = self.roots.get(share)
        if not root:
            raise Unverified("unknown share")
        if self.get(root)["mimeType"] != FOLDER:
            raise Unverified("configured root is not a folder")
        parts = path.split("/")
        if len(parts) > MAX_DEPTH:
            raise Unverified("path exceeds depth bound")
        folder = root
        for i, part in enumerate(parts):
            row = self.child(folder, part)
            if i < len(parts) - 1:
                if row["mimeType"] != FOLDER:
                    raise Unverified("non-folder path segment")
                folder = row["id"]
        if row["mimeType"] == SHORTCUT:
            details = row.get("shortcutDetails")
            if not isinstance(details, dict) or not valid_id(details.get("targetId")):
                raise Unverified("unverified shortcut")
            row = self.get(details["targetId"])
        if not is_blob(row):
            raise Unverified("only a regular stored file may be edited")
        self.below_root(row, root)
        return row

    def read_verified(self, resource):
        row = self.resolve(resource)
        before = version(row)
        data = self.client.download_blob(before.file_id, max_bytes=MAX_BYTES)
        if (not isinstance(data, bytes) or len(data) != before.size
                or sha256(data).hexdigest() != before.digest):
            raise Unverified("downloaded content differs from metadata")
        # Recheck the whole path, not just the ID: renames, replacement
        # shortcuts and newly ambiguous names also invalidate the observation.
        after = version(self.resolve(resource))
        if after != before:
            raise Unverified("file identity or version changed while reading")
        return before, data
