"""Published tool descriptions must stay compact.

tools/list once weighed 38 KB (~9,500 tokens) because the upstream-derived
docstrings were published verbatim, and every agent session paid that before
its first message. These tests pin the substitution seam in the boundary and
a hard size budget so a future tool (or a docstring edit) cannot quietly
re-inflate the surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import pytest

from agentstack_mail.app import build_mcp_server
from agentstack_mail.contract import PUBLISHED_TOOLS, RUNTIME_REQUIRED_TOOLS
from agentstack_mail.tool_descriptions import COMPACT_TOOL_DESCRIPTIONS

# Frozen by live-tools-list.json (test_actual_tool_schemas_match_the_frozen
# _live_contract); their descriptions must NOT be in the compact table.
FROZEN_DESCRIPTION_TOOLS = {"search_messages", "summarize_thread"}



def _dump_tools() -> list[dict[str, Any]]:
    async def inspect() -> list[dict[str, Any]]:
        tools = await build_mcp_server().get_tools()
        return [
            tool.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)
            for tool in tools.values()
        ]

    return asyncio.run(inspect())


def test_compact_table_covers_exactly_the_replaceable_tools() -> None:
    replaceable = PUBLISHED_TOOLS - FROZEN_DESCRIPTION_TOOLS
    assert set(COMPACT_TOOL_DESCRIPTIONS) == replaceable


def test_published_descriptions_come_from_the_compact_table() -> None:
    published = {t["name"]: t.get("description", "") for t in _dump_tools()}
    assert set(published) == PUBLISHED_TOOLS
    for name, description in published.items():
        if name in FROZEN_DESCRIPTION_TOOLS:
            continue
        assert description == COMPACT_TOOL_DESCRIPTIONS[name], name


def test_tools_list_stays_inside_the_token_budget() -> None:
    dumped = _dump_tools()
    descriptions = sum(len(t.get("description", "")) for t in dumped)
    total = len(json.dumps({"tools": dumped}))
    # Descriptions were 22,285 B before the compact table and 5,615 B after.
    # The budget leaves headroom for new tools without letting the old
    # docstring-publishing behavior sneak back (one regression re-adds ~1 KB
    # per tool, which blows through this immediately).
    assert descriptions < 8_000, f"published descriptions grew to {descriptions:,} B"
    assert total < 26_000, f"tools/list grew to {total:,} B"


def _static_profile_fingerprint(
    tools: list[dict[str, Any]], selected: set[str], required: set[str] | frozenset[str]
) -> tuple[tuple[str, ...], int, str]:
    """Test-only model-facing byte comparison, not a tool filter or cache key."""
    by_name = {}
    for tool in tools:
        if type(tool) is not dict:
            raise ValueError("invalid_tool_manifest")
        name = tool.get("name")
        description = tool.get("description", "")
        schema = tool.get("inputSchema")
        if (type(name) is not str or not name or name in by_name
                or type(description) is not str or type(schema) is not dict):
            raise ValueError("invalid_tool_manifest")
        by_name[name] = {"name": name, "description": description, "inputSchema": schema}
    if not required <= selected or not selected <= by_name.keys():
        raise ValueError("profile_capability_missing")
    # Preserve the published tool and schema order. These are selected fields
    # for an offline comparison, not the provider's exact request bytes.
    manifest = [tool for name, tool in by_name.items() if name in selected]
    wire = json.dumps(manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return tuple(tool["name"] for tool in manifest), len(wire), hashlib.sha256(wire).hexdigest()


def test_static_model_profile_fingerprint_keeps_order_and_capabilities() -> None:
    current = _dump_tools()
    # No published tool is removed. A separate future local task profile would
    # need its own reviewed capability requirements and an independent auth layer.
    full = set(PUBLISHED_TOOLS)
    required = RUNTIME_REQUIRED_TOOLS | {"search_messages"}
    assert {tool["name"] for tool in current} == full
    baseline = _static_profile_fingerprint(current, full, required)
    assert set(baseline[0]) == full and len(baseline[0]) == len(full)
    assert baseline == _static_profile_fingerprint(_dump_tools(), full, required)

    # Changing ordered prompt metadata or a schema must not reuse a manifest fingerprint.
    reversed_profile = _static_profile_fingerprint(list(reversed(current)), full, required)
    assert reversed_profile[0] == tuple(reversed(baseline[0]))
    assert reversed_profile[1] == baseline[1] and reversed_profile[2] != baseline[2]
    first = current[0]
    modified_description = [{**first, "description": first.get("description", "") + " fixture"}] + current[1:]
    assert _static_profile_fingerprint(modified_description, full, required)[2] != baseline[2]
    schema = first["inputSchema"]
    changed_schema = {**schema, "description": str(schema.get("description", "")) + " fixture"}
    modified_schema = [{**first, "inputSchema": changed_schema}] + current[1:]
    assert _static_profile_fingerprint(modified_schema, full, required)[2] != baseline[2]

    # Hypothetical omissions only: the actual advertised manifest stays full.
    for capability in sorted(required):
        with pytest.raises(ValueError, match="profile_capability_missing"):
            _static_profile_fingerprint(current, full - {capability}, required)
    with pytest.raises(ValueError, match="profile_capability_missing"):
        _static_profile_fingerprint(current, full | {"fixture_unavailable"}, required)
    with pytest.raises(ValueError, match="invalid_tool_manifest"):
        _static_profile_fingerprint(current + [first], full, required)


def test_static_profile_fixture_checks_bytes_and_rejects_missing_capabilities() -> None:
    fixture = [
        {"name": "required", "description": "試験", "inputSchema": {"type": "object"}},
        {"name": "optional", "description": "fixture", "inputSchema": {"type": "object"}},
    ]
    required = {"required"}
    names, size, digest = _static_profile_fingerprint(fixture, required, required)
    wire = json.dumps(fixture[:1], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert names == ("required",) and size == len(wire) and size > len(wire.decode("utf-8"))
    assert digest == hashlib.sha256(wire).hexdigest()
    assert _static_profile_fingerprint(fixture, {"optional", "required"}, required)[1] > size
    for selected in (set(), {"optional"}, {"required", "unknown"}):
        with pytest.raises(ValueError, match="profile_capability_missing"):
            _static_profile_fingerprint(fixture, selected, required)
    for invalid in (fixture + [fixture[0]], [None], [{"name": "required", "inputSchema": []}]):
        with pytest.raises(ValueError, match="invalid_tool_manifest"):
            _static_profile_fingerprint(invalid, required, required)
