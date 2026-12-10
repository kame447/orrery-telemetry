#!/usr/bin/env python3
"""Vendor reviewed Desktop Reader components into the Phone Reader.

Developer-only: both released applications remain self-contained.
Changed source needs a separate review and digest-pin update.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "dashboard/mobile/conversation_markdown.js"
SOURCE = "bridge/conversation_markdown.js"
DOCUMENT_SOURCE = "bridge/conversation_document.js"
QUOTE_SOURCE = "bridge/conversation_document_quote.js"
DOCUMENT_DEST = ROOT / "dashboard/mobile/conversation_document.js"

# Phone Reader uses its own compact quote icon and persistent quote gutter.
# Selection, sanitization, parsing and links remain on the Desktop source.
_DOCUMENT_ADAPTER = (
    (
        b"    const button=create('button','oc-btn oc-btn--primary oc-btn--s oc-btn--auto oc-btn--text document-quote-button');",
        b"    const button=create('button','document-quote-button');",
    ),
    (
        b"    button.innerHTML=(root.OrreryIcons?.markup('reply')||'')+'<span>Quote</span>';\n"
        b"    host.append(button);button.hidden=true;",
        b"    const ns='http://www.w3.org/2000/svg',icon=root.document.createElementNS(ns,'svg'),arrow=root.document.createElementNS(ns,'path');\n"
        b"    for(const [key,value] of Object.entries({viewBox:'0 0 16 16',fill:'none',stroke:'currentColor',\n"
        b"      'stroke-width':'1.5','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}))icon.setAttribute(key,value);\n"
        b"    arrow.setAttribute('d','M6.5 3.5l-4 4 4 4M2.5 7.5h6a5 5 0 0 1 5 5');icon.append(arrow);button.append(icon);\n"
        b"    host.append(button);button.hidden=true;view.classList.add('has-document-quote');",
    ),
    (
        b"    function hide(){selected=null;button.hidden=true;view.classList.remove('has-document-quote');}",
        b"    function hide(){selected=null;button.hidden=true;}",
    ),
    (
        b"      selected={path,heading,text};button.hidden=false;view.classList.add('has-document-quote');",
        b"      selected={path,heading,text};button.hidden=false;",
    ),
)


def adapt_document(source: bytes) -> bytes:
    for desktop, mobile in _DOCUMENT_ADAPTER:
        if source.count(desktop) != 1:
            raise ValueError("Desktop quote adapter no longer matches; review the component before updating")
        source = source.replace(desktop, mobile, 1)
    return source


_QUOTE_WRAPPER = (
    b"  function formatQuote(quote,reply){\n"
    b"    return root.OrreryDocumentQuote.formatQuote(quote,reply);\n"
    b"  }"
)
_QUOTE_PREFIX = (
    b"/* Pure document quote formatting for the cockpit and Phone Reader. */\n"
    b"(function(root){\n  'use strict';\n\n"
)
_QUOTE_SUFFIX = (
    b"\n\n  root.OrreryDocumentQuote=Object.freeze({formatQuote});\n"
    b"})(typeof window==='undefined'?globalThis:window);\n"
)


def inline_quote(source: bytes, quote: bytes) -> bytes:
    """Keep the Phone bundle self-contained without copying logic by hand."""
    if source.count(_QUOTE_WRAPPER) != 1:
        raise ValueError("Desktop quote wrapper no longer matches; review before updating")
    if not quote.startswith(_QUOTE_PREFIX) or not quote.endswith(_QUOTE_SUFFIX):
        raise ValueError("Desktop quote module wrapper no longer matches; review before updating")
    body = quote[len(_QUOTE_PREFIX):-len(_QUOTE_SUFFIX)]
    if not body.startswith(b"  const replyMarker=") or not body.endswith(b"  }"):
        raise ValueError("Desktop quote module body no longer matches; review before updating")
    return source.replace(_QUOTE_WRAPPER, body, 1)


def blob_id(source: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(source)).encode() + b"\0" + source).hexdigest()


def vendor_document(source: bytes, quote: bytes) -> bytes:
    header = (
        f"// Source: gyroid-eth/orrery {DOCUMENT_SOURCE} @ blob {blob_id(source)}; "
        f"{QUOTE_SOURCE} @ blob {blob_id(quote)} "
        "(PolyForm Perimeter License 1.0.1); mobile quote adapter v2.\n"
    )
    return header.encode() + adapt_document(inline_quote(source, quote))


def read_source(repo: Path, ref: str, path: str = SOURCE) -> tuple[str, bytes]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(repo), *args])
    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    return commit, git("show", f"{commit}:{path}")


def vendor(commit: str, source: bytes) -> bytes:
    header = (
        f"// Source: gyroid-eth/orrery {SOURCE} @ {commit[:7]} "
        # Upstream bdc41a84 explicitly relicensed the bundled parser in the
        # new release without changing its reviewed source bytes.
        "(Apache License 2.0 with the Commons Clause License Condition v1.0).\n"
    )
    return header.encode() + source


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--ref", required=True, help="Reviewed Desktop source commit")
    parser.add_argument("--write", action="store_true", help="Replace bundled copy; default is check only")
    parser.add_argument("--document", action="store_true", help="Generate the document helper with its mobile quote adapter")
    args = parser.parse_args()
    if args.document:
        commit, source = read_source(args.source_repo, args.ref, DOCUMENT_SOURCE)
        _, quote = read_source(args.source_repo, commit, QUOTE_SOURCE)
        generated = vendor_document(source, quote)
        print(f"Source: {commit}\nSHA-256: {hashlib.sha256(source).hexdigest()}\nQuote SHA-256: {hashlib.sha256(quote).hexdigest()}")
        if DOCUMENT_DEST.read_bytes() == generated:
            print("Bundled document helper matches the reviewed source and adapter.")
            return 0
        if args.write:
            DOCUMENT_DEST.write_bytes(generated)
            print("Updated bundled document helper. Review and update the independent digest pin.")
            return 0
        print("Bundled document helper differs; review the source and use --write to update.")
        return 1
    commit, source = read_source(args.source_repo, args.ref)
    print(f"Source: {commit}\nSHA-256: {hashlib.sha256(source).hexdigest()}")
    header, _, old = DEST.read_bytes().partition(b"\n")
    if header.startswith(f"// Source: gyroid-eth/orrery {SOURCE} @ ".encode()) and old == source:
        print("Bundled parser matches the reviewed source. Existing provenance retained.")
        return 0
    if args.write:
        DEST.write_bytes(vendor(commit, source))
        print("Updated bundled parser. Review and update the independent digest pin.")
        return 0
    print("Bundled parser differs; review the source and use --write to update.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
