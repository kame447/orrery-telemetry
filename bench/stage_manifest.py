"""Offline preparation manifest for the four fixed ORRERY benchmark stages.

Only expressly selected source files and fixture/oracle bytes are checked.
A match is not proof of a running build, a model-visible route, or usage.
No provider, Git, service, network, or configuration operation is performed.
The matched private fixture/oracle digests in the output stay local.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat

SCHEMA = "orrery_stage_manifest_v1"
MAX_BYTES = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}\Z")

# Public Git commit/tree pins and selected ordinary-delivery/tool surfaces.
# These fingerprint target blobs, not the whole checkout or effective runtime.
_PRODUCT_PATHS = (
    "packages/agentstack_mail/src/agentstack_mail/app.py",
    "packages/agentstack_mail/src/agentstack_mail/config.py",
    "packages/agentstack_mail/src/agentstack_mail/tool_descriptions.py",
    "integrations/codex_app/src/agentstack_codex_app/mcp_server.py",
)
_COMMON = {
    "hooks/watch_agent_mail_signals.sh": ("13905586d26fef40ec5c18b2059768cd21ef27f9", 64129),
    "hooks/notification_key.py": ("7bf0d9c5bfb22fd7f1652b8d3271ab981984ffb3", 2509),
    "packages/agentstack_mail/fixtures/live-tools-list.json": ("592251cfa3a4993255ab4e81cd0fd1cc275e50b8", 79160),
}


def _pin(commit, tree, *blobs):
    return {"commit": commit, "tree": tree,
            "files": {**dict(zip(_PRODUCT_PATHS, blobs)), **_COMMON}}


PINS = {
    "B": _pin(
        "87fd1b48f400063a9c59eee53da683d0186bae6f", "7c7e6afdc648fc8b920296b625b47adb07a44a01",
        ("7eabe6cfe730352ed5c97c69037db8d4d245287a", 420998),
        ("ec61a60a049e11556b380b24f0f1a1e0b1c0db6e", 30282),
        ("dcb1bdf27f4271f9fcab45f913af29b1bb9b2175", 4720),
        ("c9adf6dfdeb30f3fef0e3041aa31374517c8dd88", 66321),
    ),
    "C1": _pin(
        "d2429ec98f64f6501536b24431afc51f668a25d0", "ed6bafa93ab8efac2f0aa00e2972aa59e20e8ffc",
        ("e6692465218629b9df016ccb33ce4a3c9a1d2662", 421224),
        ("c3963f1d5dd1003b078f14a0b930b25457803838", 30239),
        ("dcb1bdf27f4271f9fcab45f913af29b1bb9b2175", 4720),
        ("c9adf6dfdeb30f3fef0e3041aa31374517c8dd88", 66321),
    ),
    "C2": _pin(
        "02f67e4afdd5513d6e2f5161c3d98c53849d0f93", "822647e228c22737ccbffa845bad57049fdb0a1b",
        ("e6692465218629b9df016ccb33ce4a3c9a1d2662", 421224),
        ("c3963f1d5dd1003b078f14a0b930b25457803838", 30239),
        ("9ea5370c1a0d92a467048b2f7bc5295e855ddeaa", 4812),
        ("985f90d115f7df7f10f9cd5d18e161318800cf31", 66565),
    ),
    "C3": _pin(
        "607f159a05ff6b3b69fdd6046997ebb0a40a9e2d", "6465cd1539f89dc951703b94cd1567ea8569c178",
        ("e6692465218629b9df016ccb33ce4a3c9a1d2662", 421224),
        ("c3963f1d5dd1003b078f14a0b930b25457803838", 30239),
        ("9ea5370c1a0d92a467048b2f7bc5295e855ddeaa", 4812),
        ("a4503eccb07e6a107424d7a912e8ad4060bf8138", 68210),
    ),
}


def _blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def _file_checks(expected, supplied):
    return {
        path: ("unavailable" if supplied.get(path) is None else
               "match" if (len(supplied[path]) == size and _blob_id(supplied[path]) == blob)
               else "mismatch")
        for path, (blob, size) in expected.items()
    }


def _digest_check(data: bytes | None, expected: str | None) -> dict:
    if expected is None or not isinstance(expected, str) or not SHA256.fullmatch(expected):
        return {"status": "unchecked" if expected is None else "invalid", "sha256": None}
    if data is None:
        return {"status": "unavailable", "sha256": None}
    digest = hashlib.sha256(data).hexdigest()
    return {"status": "match", "sha256": digest} if digest == expected else {
        "status": "mismatch", "sha256": None}


def _report(stage: str, pin, *, declared_commit=None, declared_tree=None,
            supplied=None, fixture=None, fixture_sha256=None, oracle=None, oracle_sha256=None):
    checking = supplied is not None
    checks = (_file_checks(pin["files"], supplied) if checking else
              dict.fromkeys(pin["files"], "unchecked"))
    identity = ("unchecked" if declared_commit is None or declared_tree is None
                else "match" if (declared_commit, declared_tree) == (pin["commit"], pin["tree"])
                else "mismatch")
    source_status = ("unchecked" if not checking else "target_files_match"
                     if all(value == "match" for value in checks.values()) else "hold")
    fixture_result = _digest_check(fixture, fixture_sha256)
    oracle_result = _digest_check(oracle, oracle_sha256)
    if (fixture_result["status"] == oracle_result["status"] == "match"
            and fixture_result["sha256"] == oracle_result["sha256"]):
        # The private oracle is not the model's input.
        oracle_result = {"status": "invalid", "sha256": None}
    matched = (source_status == "target_files_match" and identity == "match"
               and fixture_result["status"] == oracle_result["status"] == "match")
    return {
        "schema": SCHEMA,
        "stage": stage,
        "condition": "B-recreated" if stage == "B" else stage,
        "baseline": "recreated",
        "expected": {"commit": pin["commit"], "tree": pin["tree"],
                     "files": {path: {"git_blob": blob, "bytes": size}
                               for path, (blob, size) in pin["files"].items()}},
        "source": {"status": source_status, "declared_identity": identity, "checks": checks},
        "fixture": fixture_result,
        "oracle": oracle_result,
        "preparation_status": "checks_match" if matched else "hold",
        # These require separate authorized observation after preparation.
        "effective_build": None,
        "exposure": None,
        "measurement_status": "not_measured",
    }


def _read_absolute(path: Path) -> bytes | None:
    """Read a bounded regular file through non-symlink path components.

    Only explicit absolute paths are accepted. Unsupported descriptor safety
    fails closed; there is no fallback to an unguarded open.
    """
    if (path.anchor != "/" or ".." in path.parts or len(path.parts) < 2
            or not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
            or os.open not in os.supports_dir_fd):
        return None
    directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            fd = os.open("/", directory_flags)
            stack.callback(os.close, fd)
            for part in path.parts[1:-1]:
                fd = os.open(part, directory_flags, dir_fd=fd)
                stack.callback(os.close, fd)
            leaf = os.open(path.name, file_flags, dir_fd=fd)
            stack.callback(os.close, leaf)
            before = os.fstat(leaf)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
                return None
            chunks = bytearray()
            while len(chunks) <= MAX_BYTES:
                chunk = os.read(leaf, min(65536, MAX_BYTES + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            after = os.fstat(leaf)
            if (len(chunks) > MAX_BYTES or len(chunks) != before.st_size
                    or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                return None
            return bytes(chunks)
    except (OSError, ValueError, NotImplementedError):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    describe = sub.add_parser("describe", help="show planned pins; read no input files")
    describe.add_argument("stage", choices=tuple(PINS))
    verify = sub.add_parser("verify", help="check explicit offline files only")
    verify.add_argument("stage", choices=tuple(PINS))
    verify.add_argument("--source-root", required=True, type=Path)
    verify.add_argument("--declared-commit", required=True)
    verify.add_argument("--declared-tree", required=True)
    verify.add_argument("--fixture", required=True, type=Path)
    verify.add_argument("--fixture-sha256", required=True)
    verify.add_argument("--oracle", required=True, type=Path)
    verify.add_argument("--oracle-sha256", required=True)
    args = parser.parse_args(argv)
    pin = PINS[args.stage]
    if args.mode == "describe":
        result = _report(args.stage, pin)
    else:
        if not all(path.anchor == "/" and ".." not in path.parts and len(path.parts) >= 2
                   for path in (args.source_root, args.fixture, args.oracle)):
            parser.error("verification inputs must be explicit absolute paths")
        if not all(SHA256.fullmatch(value) for value in (args.fixture_sha256, args.oracle_sha256)):
            parser.error("fixture/oracle fingerprints must be lowercase SHA-256")
        result = _report(args.stage, pin,
                         declared_commit=args.declared_commit, declared_tree=args.declared_tree,
                         supplied={path: _read_absolute(args.source_root / path) for path in pin["files"]},
                         fixture=_read_absolute(args.fixture), fixture_sha256=args.fixture_sha256,
                         oracle=_read_absolute(args.oracle), oracle_sha256=args.oracle_sha256)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if args.mode == "describe" or result["preparation_status"] == "checks_match" else 1


if __name__ == "__main__":
    raise SystemExit(main())
