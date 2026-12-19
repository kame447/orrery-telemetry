"""Single-client name resolution and conditional editing for the Drive pilot.

The documented search response has pagination but no completeness flag.
Never pretend it is an authoritative directory snapshot. Write candidates
must also match an explicit operator-selected file ID within the share.
"""
from .coordinator import resource_name
from .drive_catalog import Catalog, MAX_PAGES, SHORTCUT, Unverified, metadata, parent_of, valid_id
from .drive_conditional import ConditionalDrive, Editor, PrivateHeadDrive


def mcp_metadata(row, expected_id):
    if not isinstance(row, dict):
        raise Unverified("invalid MCP file metadata")
    value = {
        "id": row.get("id"),
        "name": row.get("title"),
        "mimeType": row.get("mimeType"),
        "trashed": row.get("trashed"),
    }
    if "parentId" in row:
        parent = row["parentId"]
        if not valid_id(parent):
            raise Unverified("invalid MCP parent")
        value["parents"] = [parent]
    if row.get("mimeType") == SHORTCUT:
        details = row.get("shortcutDetails")
        if (not isinstance(details, dict)
                or not valid_id(details.get("targetFileId"))
                or details.get("targetUrl")):
            raise Unverified("shortcut does not identify a Drive file")
        value["shortcutDetails"] = {"targetId": details["targetFileId"]}
    return metadata(value, expected_id)


class McpCatalog(Catalog):
    """Use the same authenticated MCP callable for lookup and content I/O.

    Root/path validation reuses the REST catalog's ancestry checks. Unlike
    REST files.list, MCP search_files cannot explicitly attest completeness;
    require a resource-to-file-ID binding selected by the operator. A path
    still has to resolve to that file; a binding is never a bypass.
    """
    def __init__(self, call, roots, pins):
        super().__init__(call, roots)
        if not isinstance(pins, dict) or not pins:
            raise ValueError("explicit resource-to-file-ID bindings required")
        for path, file_id in pins.items():
            if not valid_id(file_id) or resource_name(path)[11:].split("/", 1)[0] not in self.roots:
                raise ValueError("invalid pinned resource")
        self.pins = dict(pins)
        self.call = call

    def get(self, file_id):
        if not valid_id(file_id):
            raise Unverified("invalid file ID")
        row = self.call("get_file_metadata", {
            "fileId": file_id, "excludeContentSnippets": True})
        return mcp_metadata(row, file_id)

    def child(self, folder, name):
        # resource_name already refuses backslash and control characters;
        # escape an ordinary apostrophe in an exact full-title query.
        if not valid_id(folder) or not isinstance(name, str) or not name or any(
                c == "\\" or not c.isprintable() for c in name):
            raise Unverified("invalid child selector")
        title = name.replace("'", "\\'")
        query = f"title = '{title}' and parentId = '{folder}' and trashed = false"
        matches, seen = {}, set()
        token = None
        for _ in range(MAX_PAGES):
            args = {"query": query, "pageSize": 100, "excludeContentSnippets": True}
            if token is not None:
                args["pageToken"] = token
            page = self.call("search_files", args)
            if (not isinstance(page, dict) or not isinstance(page.get("files"), list)
                    or page.get("incompleteSearch") is True or page.get("truncated") is True):
                raise Unverified("invalid or incomplete MCP search")
            for raw in page["files"]:
                if not isinstance(raw, dict):
                    raise Unverified("invalid MCP search entry")
                row = mcp_metadata(raw, raw.get("id"))
                if row["name"] != name or parent_of(row) != folder:
                    raise Unverified("inconsistent MCP search entry")
                prior = matches.get(row["id"])
                if prior is not None and prior != row:
                    raise Unverified("file changed across search pages")
                # Google documents repeated results across page boundaries.
                # Only identical entries of the same ID may be coalesced.
                matches[row["id"]] = row
                if len(matches) > 1:
                    raise Unverified("duplicate name")
            token = page.get("nextPageToken")
            if token is None or token == "":
                break
            if (not isinstance(token, str) or len(token) > 8192
                    or token in seen or not token.isprintable()):
                raise Unverified("invalid MCP page token")
            seen.add(token)
        else:
            raise Unverified("MCP search exceeded page bound")
        if len(matches) != 1:
            raise Unverified("pinned path not found")
        file_id = next(iter(matches))
        row = self.get(file_id)
        if row != matches[file_id]:
            raise Unverified("file moved or changed during lookup")
        return row

    def resolve(self, resource):
        resource_name(resource)
        expected = self.pins.get(resource)
        if expected is None:
            raise Unverified("resource has no explicit file-ID binding")
        row = super().resolve(resource)
        if row["id"] != expected:
            raise Unverified("resource differs from pinned file ID")
        return row

    def read_verified(self, resource):
        row = self.resolve(resource)
        proof, data = ConditionalDrive(self.call).read(row["id"], row["mimeType"])
        if self.resolve(resource) != row:
            raise Unverified("resource changed while reading")
        return proof, data


def open_editor(database, call, roots, pins, *, read_private_head=None):
    """Use authorized clients for the same account. No token or transport fallback."""
    drive = (ConditionalDrive(call) if read_private_head is None
             else PrivateHeadDrive(call, read_private_head))
    return Editor(database, McpCatalog(call, roots, pins), drive)
