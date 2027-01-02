from base64 import b64decode, b64encode
from copy import deepcopy
from uuid import uuid4

import pytest

from experiments.shared_workspace.coordinator import Busy
from experiments.shared_workspace.drive_catalog import FOLDER, SHORTCUT, Unverified
from experiments.shared_workspace.drive_mcp_catalog import McpCatalog, open_editor

A = "resource://share/folder/notes.txt"
B = "resource://share/alias.txt"
QUOTE = "resource://share/folder/owner's notes.txt"
MIME = "text/plain"


def entry(file_id, title, mime, parent=None, **extra):
    result = dict(id=file_id, title=title, mimeType=mime, trashed=False, **extra)
    if parent is not None:
        result["parentId"] = parent
    return result


def blob(file_id="file", title="notes.txt", parent="sub"):
    return entry(file_id, title, MIME, parent, fileSize="7", etag="opaque-version-1",
                 readOnly=False, capabilities={"canEdit": True})


class Fixture:
    """Documented official MCP shape, with a single callable for every tool."""
    def __init__(self):
        self.rows = {r["id"]:r for r in [
            entry("root", "fixture", FOLDER),
            entry("sub", "folder", FOLDER, "root"),
            blob(),
            entry("alias", "alias.txt", SHORTCUT, "root",
                  shortcutDetails={"targetFileId":"file","targetMimeType":MIME}),
            blob("quoted", "owner's notes.txt"),
        ]}
        self.paths = {
            "title = 'folder' and parentId = 'root' and trashed = false": ("root", "folder"),
            "title = 'notes.txt' and parentId = 'sub' and trashed = false": ("sub", "notes.txt"),
            "title = 'alias.txt' and parentId = 'root' and trashed = false": ("root", "alias.txt"),
            "title = 'owner\\'s notes.txt' and parentId = 'sub' and trashed = false": ("sub","owner's notes.txt"),
        }
        self.content = {"file":b"initial", "quoted":b"initial"}
        self.history = {}
        self.calls = []
        self.pages = None

    def __call__(self,name,args):
        self.calls.append((name,deepcopy(args)))
        if name == "search_files":
            assert args["excludeContentSnippets"] is True and args["pageSize"] == 100
            parent,title = self.paths[args["query"]]
            if self.pages and title == "notes.txt":
                return deepcopy(self.pages[args.get("pageToken")])
            return {"files":[deepcopy(r) for r in self.rows.values()
                             if r.get("parentId") == parent and r["title"] == title
                             and r["trashed"] is False]}
        file_id = args["fileId"]
        row = self.rows[file_id]
        if name == "get_file_metadata":
            assert args["excludeContentSnippets"] is True
            return deepcopy(row)
        if name == "download_file_content":
            data = self.history[(file_id,args["revisionId"])] if "revisionId" in args else self.content[file_id]
            return dict(id=file_id,mimeType=row["mimeType"],content=b64encode(data).decode())
        assert name == "upload_file_revision"
        assert args["etag"] == row["etag"]
        assert args["contentMimeType"] == row["mimeType"]
        data = b64decode(args["base64Content"])
        self.content[file_id] = data
        row.update(etag="opaque-version-2",fileSize=str(len(data)))
        self.history[(file_id,"revision-2")] = data
        return dict(id="revision-2",fileEtag=row["etag"],mimeType=row["mimeType"])


@pytest.fixture
def rig():
    fixture = Fixture()
    roots = {"share":"root"}
    pins = {A:"file", B:"file", QUOTE:"quoted"}
    return fixture, roots, pins


def test_single_authenticated_client_can_read_save_and_handoff(tmp_path, rig):
    call,roots,pins = rig
    editor = open_editor(tmp_path/"authority.sqlite",call,roots,pins)
    lease = editor.acquire(A,"Mac")
    assert lease.data == b"initial"
    with pytest.raises(Busy):
        editor.acquire(B,"lab")
    assert editor.save_and_release(lease,uuid4().hex,b"updated") == "revision-2"
    assert editor.acquire(B,"lab").data == b"updated"
    uploads = [a for n,a in call.calls if n == "upload_file_revision"]
    assert len(uploads) == 1 and uploads[0]["etag"] == "opaque-version-1"
    assert any(n=="download_file_content" and a.get("revisionId")=="revision-2" for n,a in call.calls)


def test_pinned_apostrophe_filename_uses_exact_title(rig):
    call,roots,pins = rig
    catalog = McpCatalog(call,roots,pins)
    proof,data = catalog.read_verified(QUOTE)
    assert proof.file_id == "quoted" and data == b"initial"
    assert any(n=="search_files" and a["query"].startswith("title = 'owner\\'s notes.txt'")
               for n,a in call.calls)


def test_unpinned_path_refused_before_search(rig):
    call,roots,pins = rig
    with pytest.raises(Unverified,match="no explicit"):
        McpCatalog(call,roots,pins).resolve("resource://share/folder/unselected.txt")
    assert not call.calls


def test_renamed_replacement_cannot_be_edited_via_old_binding(rig):
    call,roots,pins = rig
    call.rows["file"]["title"] = "moved.txt"
    call.rows["replacement"] = blob("replacement")
    with pytest.raises(Unverified,match="pinned"):
        McpCatalog(call,roots,pins).resolve(A)


def test_duplicate_names_across_pages_are_not_resolved_by_pin(rig):
    call,roots,pins = rig
    call.pages = {None:{"files":[call.rows["file"]],"nextPageToken":"next"},
                  "next":{"files":[blob("duplicate")]}}
    with pytest.raises(Unverified,match="duplicate"):
        McpCatalog(call,roots,pins).resolve(A)


def test_identical_file_id_repeated_across_pages_is_not_a_second_file(rig):
    call,roots,pins = rig
    call.pages = {None:{"files":[call.rows["file"]],"nextPageToken":"next"},
                  "next":{"files":[call.rows["file"]]}}
    assert McpCatalog(call,roots,pins).resolve(A)["id"] == "file"


@pytest.mark.parametrize("change", [
    {"parentId":"outside"}, {"trashed":True},
    {"title":"renamed"}, {"mimeType":FOLDER},
])
def test_inconsistent_repeated_search_entry_fails(rig,change):
    call,roots,pins = rig
    call.pages = {None:{"files":[call.rows["file"]],"nextPageToken":"next"},
                  "next":{"files":[call.rows["file"] | change]}}
    with pytest.raises(Unverified):
        McpCatalog(call,roots,pins).resolve(A)


@pytest.mark.parametrize("details", [
    {"targetUrl":"https://example.invalid"}, {"targetFileId":"file","targetUrl":"https://example.invalid"},
    {"targetFileId":"quoted"}, {"targetFileId":"alias"},
])
def test_shortcut_must_still_resolve_to_pinned_blob(rig,details):
    call,roots,pins = rig
    call.rows["alias"]["shortcutDetails"] = details
    with pytest.raises(Unverified):
        McpCatalog(call,roots,pins).resolve(B)


def test_shortcut_target_moved_outside_root_cannot_be_used(rig):
    call,roots,pins = rig
    call.rows["outside"] = entry("outside","elsewhere",FOLDER)
    call.rows["file"]["parentId"] = "outside"
    with pytest.raises(Unverified):
        McpCatalog(call,roots,pins).resolve(B)


@pytest.mark.parametrize("page", [
    {"files":[],"nextPageToken":False}, {"files":[],"nextPageToken":17},
    {"files":[],"truncated":True}, {"files":[],"incompleteSearch":True},
])
def test_unusable_search_response_refused(rig,page):
    call,roots,pins = rig
    call.pages = {None:page}
    with pytest.raises(Unverified):
        McpCatalog(call,roots,pins).resolve(A)


def test_repeated_pagination_token_refused(rig):
    call,roots,pins = rig
    call.pages = {None:{"files":[],"nextPageToken":"same"},
                  "same":{"files":[],"nextPageToken":"same"}}
    with pytest.raises(Unverified,match="page token"):
        McpCatalog(call,roots,pins).resolve(A)


def test_old_metadata_contract_without_trashed_cannot_enable_resolution(rig):
    call,roots,pins = rig
    call.rows["root"].pop("trashed")
    with pytest.raises(Unverified):
        McpCatalog(call,roots,pins).resolve(A)


def private_head(**changes):
    return dict(id="file", mimeType=MIME, parents=["sub"], ownedByMe=True,
                trashed=False, shared=False, headRevisionId="revision-2") | changes


def test_private_head_confirms_saved_blob_without_downloading_historical_revision(tmp_path, rig):
    call, roots, pins = rig

    def live_tools(name, args):
        assert "revisionId" not in args  # A blob revision need not be kept forever.
        return call(name, args)

    editor = open_editor(tmp_path/"authority.sqlite", live_tools, roots, pins,
                         read_private_head=lambda file_id: private_head(id=file_id))
    lease = editor.acquire(A, "Mac")
    with pytest.raises(Busy):
        editor.acquire(B, "lab")
    assert editor.save_and_release(lease, uuid4().hex, b"updated") == "revision-2"
    assert editor.acquire(B, "lab").data == b"updated"


def test_wrong_current_head_holds_lease_and_rechecks_receipt_without_upload(tmp_path, rig):
    from experiments.shared_workspace.coordinator import Uncertain

    call, roots, pins = rig
    head = private_head(headRevisionId="different-revision")
    editor = open_editor(tmp_path/"authority.sqlite", call, roots, pins,
                         read_private_head=lambda _: head)
    lease = editor.acquire(A, "Mac")
    op = uuid4().hex
    with pytest.raises(Uncertain, match="not confirmed"):
        editor.save_and_release(lease, op, b"updated")
    with pytest.raises(Busy):
        editor.acquire(B, "lab")
    head["headRevisionId"] = "revision-2"
    assert editor.save_and_release(lease, op, b"updated") == "revision-2"
    assert editor.acquire(B, "lab").data == b"updated"
    assert [name for name, _ in call.calls].count("upload_file_revision") == 1


@pytest.mark.parametrize("change", [
    {"shared": True}, {"shared": None}, {"driveId": "shared-drive"},
    {"ownedByMe": False}, {"parents": ["sub", "other"]}, {"trashed": True},
    {"id": "other"}, {"mimeType": FOLDER}, {"headRevisionId": ""},
])
def test_private_head_rejects_unverified_scope_before_upload(tmp_path, rig, change):
    call, roots, pins = rig
    editor = open_editor(tmp_path/"authority.sqlite", call, roots, pins,
                         read_private_head=lambda _: private_head(**change))
    lease = editor.acquire(A, "Mac")
    with pytest.raises(Unverified, match="private Drive"):
        editor.save_and_release(lease, uuid4().hex, b"updated")
    assert all(name != "upload_file_revision" for name, _ in call.calls)
    assert editor.abandon(lease)  # No upload intent was recorded.


def test_private_head_changes_in_confirmation_hold_lease(tmp_path, rig):
    from experiments.shared_workspace.coordinator import Uncertain

    call, roots, pins = rig
    evidence = iter([private_head(), private_head(), private_head(parents=["other"])])
    editor = open_editor(tmp_path/"authority.sqlite", call, roots, pins,
                         read_private_head=lambda _: next(evidence))
    lease = editor.acquire(A, "Mac")
    with pytest.raises(Uncertain, match="not confirmed"):
        editor.save_and_release(lease, uuid4().hex, b"updated")
    with pytest.raises(Busy):
        editor.acquire(B, "lab")
