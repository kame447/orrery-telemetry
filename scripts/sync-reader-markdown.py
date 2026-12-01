#!/usr/bin/env python3
"""Vendor a reviewed Desktop Markdown parser into the Phone Reader.

Developer-only: both released applications remain self-contained.
A changed parser needs a separate review and digest-pin update.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "dashboard/mobile/conversation_markdown.js"
SOURCE = "bridge/conversation_markdown.js"


def read_source(repo: Path, ref: str) -> tuple[str, bytes]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(repo), *args])
    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    return commit, git("show", f"{commit}:{SOURCE}")


def vendor(commit: str, source: bytes) -> bytes:
    header = (
        f"// Source: gyroid-eth/orrery {SOURCE} @ {commit[:7]} "
        "(PolyForm Perimeter 1.0.1).\n"
    )
    return header.encode() + source


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--ref", required=True, help="Reviewed Desktop source commit")
    parser.add_argument("--write", action="store_true", help="Replace bundled copy; default is check only")
    args = parser.parse_args()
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
