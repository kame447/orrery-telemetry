"""Synthetic component fingerprints only; never provider cache key or migration proof.

No installed user instructions, real prompt, tool catalog, or live session is
read here. The fixed fixture key has no security value. A future diagnostic
would need a per-comparison secret and explicit authorization to read any real
bytes, and would report equality/length without exporting the fingerprint.
"""
import hashlib
import hmac
import json

import pytest

from test_harness_instructions import ROOT, SHARED, renderer


_REQUIRED = {"system", "managed", "unmanaged", "tools", "other"}
_KEY = b"fixture-comparison-only".ljust(32, b"!")


def _fixture_prefix_receipt(parts, *, key=_KEY):
    """Compare ordered, observed synthetic components; missing stays unknown."""
    if type(key) is not bytes or len(key) < 32:
        raise ValueError("invalid synthetic comparison key")
    if type(parts) not in (list, tuple):
        raise ValueError("invalid synthetic components")
    digest = hmac.new(key, b"orrery-fixture-prefix-v1\0", hashlib.sha256)
    observed = set()
    size = 0
    for label, body in parts:
        if type(label) is not str or label not in _REQUIRED:
            raise ValueError("unknown synthetic component")
        if body is None:
            return None
        if type(body) is not bytes:
            raise ValueError("invalid synthetic component bytes")
        observed.add(label)
        size += len(body)
        # Explicit boundaries distinguish order, segmentation and repetition.
        for segment in (label.encode("ascii"), body):
            digest.update(len(segment).to_bytes(8, "big"))
            digest.update(segment)
    if observed != _REQUIRED:
        return None
    return len(parts), size, digest.digest()


def _parts(block, outside=b"fixture note"):
    return [
        ("system", b"fixture system"),
        ("managed", block),
        ("unmanaged", outside),
        ("tools", b"fixture tools"),
        ("other", b""),
    ]


@pytest.mark.parametrize("instance", [False, True], ids=["project", "instance"])
@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_same_rendered_managed_bytes_not_provenance_or_full_provider_prefix(provider, instance):
    template = (ROOT / "claude/CLAUDE.md").read_bytes() if provider == "claude" else SHARED
    if instance:
        catalog = json.loads((ROOT / "bin/lib/instruction_templates.json").read_bytes())
        template = renderer._instance_provider_template(catalog, provider, template)
    # Invoke the same pure renderer twice without using its process-local cache.
    render = renderer.render.__wrapped__
    args = (provider, template, "/fixture/install", "/fixture/project")
    first = render(*args, instance=instance)
    same = render(*args, instance=instance)
    original_hash = renderer.sha(first)
    assert first == same and original_hash == renderer.sha(same)
    assert _fixture_prefix_receipt(_parts(first)) == _fixture_prefix_receipt(_parts(same))
    moved = render(provider, template, "/fixture/other-install", args[3], instance=instance)
    assert moved != first
    assert _fixture_prefix_receipt(_parts(moved)) != _fixture_prefix_receipt(_parts(first))
    other_project = render(provider, template, args[2], "/fixture/other-project", instance=instance)
    # In instance scope those project inputs can produce the same instructions;
    # byte equality neither approves a scope change nor authenticates identity.
    assert (other_project == first) is instance

    historical = render(provider, renderer.before_acknowledge_rule(template), args[2], args[3],
                        instance=instance)
    crlf = first.replace(b"\n", b"\r\n")
    # Engine.provenance accepts normalized historical layout; the diagnostic
    # preserves exact bytes and never changes existing template/receipt hashes.
    assert crlf.replace(b"\r\n", b"\n") == first
    assert renderer.block_bytes(crlf) == crlf
    assert renderer.sha(first) == original_hash
    for different in (historical, crlf):
        assert different != first
        assert _fixture_prefix_receipt(_parts(different)) != _fixture_prefix_receipt(_parts(first))

    # Equal managed spans say nothing about the instructions outside them.
    outside_a = b"fixture note A\n"
    outside_b = b"fixture note B\n"
    assert renderer.block_bytes(outside_a+first) == renderer.block_bytes(outside_b+first) == first
    assert _fixture_prefix_receipt(_parts(first, outside_a)) != _fixture_prefix_receipt(_parts(first, outside_b))


def test_fixture_prefix_reference_keeps_unknown_order_and_repetition_distinct():
    parts = _parts(b"fixture managed")
    receipt = _fixture_prefix_receipt(parts)
    assert receipt is not None and receipt[:2] == (5, sum(len(body) for _, body in parts))
    assert _fixture_prefix_receipt(parts, key=b"x"*32) != receipt
    assert _fixture_prefix_receipt(parts[:-1]) is None
    assert _fixture_prefix_receipt([*parts[:-1], ("other", None)]) is None
    assert _fixture_prefix_receipt([*parts[:-1], ("other", b"")]) == receipt
    assert _fixture_prefix_receipt([parts[1], parts[0], *parts[2:]]) != receipt
    repeated = _fixture_prefix_receipt([*parts, parts[1]])
    assert repeated[:2] == (6, receipt[1]+len(parts[1][1])) and repeated[2] != receipt[2]
    one = [("system", b"ab"), ("managed", b"c"), *parts[2:]]
    two = [("system", b"a"), ("managed", b"bc"), *parts[2:]]
    assert b"".join(body for _, body in one) == b"".join(body for _, body in two)
    assert _fixture_prefix_receipt(one) != _fixture_prefix_receipt(two)
