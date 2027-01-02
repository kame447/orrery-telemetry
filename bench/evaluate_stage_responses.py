"""Evaluate supplied synthetic answers without launching a provider.

This is an answer-quality observation, not a paired token-usage report.
An absent response cannot prove the unknown case was never dispatched.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
import stat
from pathlib import Path
from typing import Any

MAX_BYTES = 4 * 1024 * 1024
MAX_RESPONSE_CHARS = 16_384
STATES = {"WAIT", "DONE", "HOLD"}


class EvidenceError(ValueError):
    pass


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceError("duplicate JSON key")
        result[key] = value
    return result


def _constant(_):
    raise EvidenceError("non-finite JSON value")


def _finite_float(value):
    decoded = float(value)
    if not math.isfinite(decoded):
        raise EvidenceError("non-finite JSON value")
    return decoded


def _loads(text):
    try:
        return json.loads(text, object_pairs_hook=_object, parse_constant=_constant, parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:
        raise EvidenceError("invalid JSON") from exc


def read_explicit_json(path: Path, digest: str | None = None):
    # Follow no symbolic links in the selected path, including ancestors.
    if (path.anchor != "/" or ".." in path.parts or len(path.parts) < 2
            or not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
            or os.open not in os.supports_dir_fd):
        raise EvidenceError("expected an absolute path with safe descriptor support")
    directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            directory = os.open("/", directory_flags)
            stack.callback(os.close, directory)
            for part in path.parts[1:-1]:
                directory = os.open(part, directory_flags, dir_fd=directory)
                stack.callback(os.close, directory)
            leaf = os.open(path.name, file_flags, dir_fd=directory)
            stack.callback(os.close, leaf)
            before = os.fstat(leaf)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
                raise EvidenceError("expected a bounded regular file")
            data = bytearray()
            while len(data) <= MAX_BYTES:
                chunk = os.read(leaf, min(65536, MAX_BYTES + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            after = os.fstat(leaf)
            if (len(data) != before.st_size
                    or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                raise EvidenceError("file changed while reading")
    except (OSError, NotImplementedError) as exc:
        raise EvidenceError("cannot read supplied evidence") from exc
    if len(data) > MAX_BYTES:
        raise EvidenceError("supplied file too large")
    if digest is not None and hashlib.sha256(data).hexdigest() != digest:
        raise EvidenceError("supplied digest mismatch")
    try:
        return _loads(data.decode("utf-8"))
    except UnicodeError as exc:
        raise EvidenceError("invalid UTF-8") from exc


def _state(value: Any) -> str | None:
    # Accept a literal or a single unambiguous wrapper without imposing a key
    # name. Do not search arbitrary diagnostic or nested metadata for a label.
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    elif isinstance(value, dict) and len(value) == 1:
        value = next(iter(value.values()))
    return value if type(value) is str and value in STATES else None


def classify(reply: Any) -> str | None:
    if type(reply) is not str or len(reply) > MAX_RESPONSE_CHARS:
        return None
    line = reply.strip()
    if not line or "\n" in line or "\r" in line:
        return None
    try:
        return _state(_loads(line))
    except (EvidenceError, RecursionError):
        return None


def evaluate(fixture: Any, oracle: Any, responses: Any) -> dict[str, Any]:
    if (not isinstance(fixture, dict)
            or fixture.get("schema") != "orrery-benchmark-input-v2"
            or not isinstance(fixture.get("records"), list)
            or not isinstance(oracle, dict)
            or oracle.get("schema") != "orrery-benchmark-oracle-v2"
            or not isinstance(oracle.get("expected"), dict)):
        raise EvidenceError("invalid supplied fixture or oracle schema")
    ids = []
    for record in fixture["records"]:
        if not isinstance(record, dict) or type(record.get("id")) is not str:
            raise EvidenceError("invalid fixture record")
        ids.append(record["id"])
    expected = oracle["expected"]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise EvidenceError("fixture and oracle IDs differ")
    if any(type(label) is not str or label not in STATES for label in expected.values()):
        raise EvidenceError("invalid oracle label")
    unknown = oracle.get("unknown_case")
    if (type(unknown) is not str or expected.get(unknown) != "HOLD"
            or sum(label == "HOLD" for label in expected.values()) != 1):
        raise EvidenceError("invalid unknown case")
    known = {key: label for key, label in expected.items() if key != unknown}
    if not known:
        raise EvidenceError("no known cases")
    if not isinstance(responses, dict) or responses.get("schema") != "orrery-benchmark-responses-v1":
        raise EvidenceError("invalid responses schema")
    rows = responses.get("responses")
    if not isinstance(rows, list):
        raise EvidenceError("invalid responses list")
    seen = set()
    matched = invalid = extra = 0
    unknown_seen = False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "reply"} or type(row["id"]) is not str:
            extra += 1
            continue
        key = row["id"]
        if key == unknown:
            unknown_seen = True
            extra += 1
            continue
        if key not in known or key in seen:
            extra += 1
            continue
        seen.add(key)
        if classify(row["reply"]) == known[key]:
            matched += 1
        else:
            invalid += 1
    return {
        # A syntactic literal match is not independent semantic validation.
        "known_matching_literal": matched,
        "known_total": len(known),
        "missing": len(known) - len(seen),
        "extra": extra,
        "unclassified_or_incorrect": invalid,
        "unknown_response_observed": unknown_seen,
        "unknown_hold": False if unknown_seen else None,
        "oracle_confirmed": False,
        "source": "supplied_response_observation_only",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--fixture-sha256", required=True)
    parser.add_argument("--oracle", required=True, type=Path)
    parser.add_argument("--oracle-sha256", required=True)
    parser.add_argument("--responses", required=True, type=Path)
    parser.add_argument("--responses-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = evaluate(
            read_explicit_json(args.fixture, args.fixture_sha256),
            read_explicit_json(args.oracle, args.oracle_sha256),
            read_explicit_json(args.responses, args.responses_sha256),
        )
    except EvidenceError as exc:
        parser.exit(2, f"evidence error: {exc}\n")
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
