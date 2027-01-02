from copy import deepcopy
from hashlib import sha256

import pytest

from experiments.shared_workspace.drive_catalog import Catalog, FOLDER, SHORTCUT, MAX_BYTES, Unverified, version


def entry(file_id, name, kind, parent=None, **extra):
    row = dict(id=file_id, name=name, mimeType=kind, trashed=False, **extra)
    if parent is not None:
        row["parents"] = [parent]
    return row


def blob(file_id="doc", name="notes.txt", parent="sub", data=b"initial", **extra):
    return entry(file_id, name, "text/plain", parent, **(
        dict(version="12", headRevisionId="opaque-revision", size=str(len(data)),
             sha256Checksum=sha256(data).hexdigest()) | extra))


class Client:
    def __init__(self):
        self.rows = {r["id"]: r for r in [
            entry("root", "fixture", FOLDER),
            entry("sub", "folder", FOLDER, "root"),
            blob(),
            entry("alias", "alias.txt", SHORTCUT, "root",
                  shortcutDetails={"targetId": "doc", "targetMimeType": "text/plain"}),
        ]}
        self.data = {"doc": b"initial"}
        self.page_size = 1
        self.incomplete = False
        self.after_download = None

    def get_file(self, file_id, *, fields):
        assert "headRevisionId" in fields
        return deepcopy(self.rows.get(file_id))

    def list_children(self, parent, name, *, page_token, fields):
        assert "shortcutDetails" in fields
        matches = [deepcopy(row) for row in self.rows.values()
                   if row.get("parents") == [parent] and row["name"] == name
                   and row["trashed"] is False]
        start = int(page_token or 0)
        result = {"files": matches[start:start+self.page_size],
                  "incompleteSearch": self.incomplete}
        if start + self.page_size < len(matches):
            result["nextPageToken"] = str(start+self.page_size)
        return result

    def download_blob(self, file_id, *, max_bytes):
        assert max_bytes == MAX_BYTES
        data = self.data[file_id]
        if self.after_download:
            self.after_download()
        return data


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def catalog(client):
    return Catalog(client, {"research": "root"})


DIRECT = "resource://research/folder/notes.txt"
ALIAS = "resource://research/alias.txt"


def test_direct_path_and_shortcut_share_canonical_file_id(catalog):
    assert catalog.resolve(DIRECT)["id"] == catalog.resolve(ALIAS)["id"] == "doc"
    proof, data = catalog.read_verified(ALIAS)
    assert (proof.file_id, proof.generation, proof.revision, data) == (
        "doc", "12", "opaque-revision", b"initial")


def test_rename_preserves_id_but_old_path_fails(client, catalog):
    client.rows["doc"]["name"] = "renamed.txt"
    assert catalog.resolve(ALIAS)["id"] == "doc"
    with pytest.raises(Unverified):
        catalog.resolve(DIRECT)
    assert catalog.resolve("resource://research/folder/renamed.txt")["id"] == "doc"


def test_duplicate_names_across_pages_are_ambiguous(client, catalog):
    client.rows["duplicate"] = blob(file_id="duplicate")
    with pytest.raises(Unverified, match="duplicate name"):
        catalog.resolve(DIRECT)


def test_incomplete_listing_is_not_authoritative(client, catalog):
    client.incomplete = True
    with pytest.raises(Unverified, match="incomplete"):
        catalog.resolve(DIRECT)


@pytest.mark.parametrize("parents", [[], ["sub", "root"], ["external"], ["doc"]])
def test_shortcut_target_must_be_inside_root(client, catalog, parents):
    client.rows["doc"]["parents"] = parents
    with pytest.raises(Unverified):
        catalog.resolve(ALIAS)


@pytest.mark.parametrize("kind", [FOLDER, SHORTCUT, "application/vnd.google-apps.document"])
def test_shortcut_to_native_or_folder_is_refused(client, catalog, kind):
    client.rows["doc"]["mimeType"] = kind
    with pytest.raises(Unverified):
        catalog.resolve(ALIAS)


@pytest.mark.parametrize("field,value", [
    ("version", "0"), ("version", 12), ("headRevisionId", None),
    ("sha256Checksum", None), ("size", str(MAX_BYTES+1)), ("size", "-1"),
])
def test_missing_or_invalid_content_proof(client, catalog, field, value):
    client.rows["doc"][field] = value
    with pytest.raises(Unverified):
        catalog.read_verified(ALIAS)


def test_download_hash_mismatch_fails(client, catalog):
    client.data["doc"] = b"changed"
    with pytest.raises(Unverified, match="content differs"):
        catalog.read_verified(ALIAS)


@pytest.mark.parametrize("changed", [
    {"version": "25"}, {"headRevisionId": "another-revision"},
    {"name": "renamed.txt"}, {"trashed": True}, {"parents": ["outside"]},
])
def test_readback_fails_if_file_changed_during_download(client, catalog, changed):
    client.after_download = lambda: client.rows["doc"].update(changed)
    with pytest.raises(Unverified):
        catalog.read_verified(DIRECT)


def test_shortcut_retarget_during_download_fails(client, catalog):
    client.rows["replacement"] = blob(file_id="replacement", name="replacement.txt")
    client.after_download = lambda: client.rows["alias"]["shortcutDetails"].update(targetId="replacement")
    with pytest.raises(Unverified):
        catalog.read_verified(ALIAS)


def test_duplicate_created_during_download_fails(client, catalog):
    client.after_download = lambda: client.rows.update(duplicate=blob(file_id="duplicate"))
    with pytest.raises(Unverified, match="duplicate name"):
        catalog.read_verified(DIRECT)


def test_version_is_opaque_not_incremented_by_client(client):
    client.rows["doc"]["version"] = "999999999"
    assert version(client.rows["doc"]).generation == "999999999"
