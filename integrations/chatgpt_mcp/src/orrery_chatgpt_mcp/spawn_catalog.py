"""Resolve MCP launch selectors from the trusted loopback dashboard catalog.

Only identifiers are exported; URLs, credentials, and arbitrary launch flags
never cross the MCP boundary. The dashboard remains the final admission check.
"""
from __future__ import annotations

import re

PROVIDER_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
MODEL_ID_LIMIT = 256
MODEL_SELECTOR_RE = re.compile(rf"(?!-)[^\x00-\x20\x7f]{{1,{MODEL_ID_LIMIT}}}")
EFFORT_RE = re.compile(r"[a-z][a-z0-9_-]{0,15}")
NATIVE_HARNESSES = {"claude": "claude-code", "codex": "codex-cli", "gemini": "antigravity"}
MANAGED_HARNESSES = ("dsh", "hermes")


def _valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_model_selector(value):
    # Match the dynamic inventory grammar in hooks/native_server_models.py.
    return _valid(MODEL_SELECTOR_RE, value) and value == value.strip()


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _available_models(provider):
    raw = provider.get("models")
    if not isinstance(raw, list):
        return []
    dynamic = provider.get("dynamic_models") is True and provider.get("model_source") in ("server", "opencode-go")
    models = []
    for entry in raw:
        row = entry if isinstance(entry, dict) else {"id": entry}
        model_id = row.get("id")
        valid = valid_model_selector(model_id) if dynamic else _valid(MODEL_RE, model_id)
        if valid and row.get("model_state", "available") in ("available", "loaded"):
            models.append(row)
    return models


def _harnesses(provider, model):
    if provider["id"] in NATIVE_HARNESSES:
        expected = NATIVE_HARNESSES[provider["id"]]
        return [row for row in _rows(provider.get("harnesses"))
                if row.get("id") == expected and row.get("available") is True]
    return [row for row in _rows(model.get("harnesses"))
            if row.get("id") in MANAGED_HARNESSES and row.get("available") is True]


def _efforts(provider, model, harness):
    if provider["id"] in NATIVE_HARNESSES:
        values = provider.get("model_efforts", {})
        raw = values.get(model["id"], []) if isinstance(values, dict) else []
    else:
        raw = harness.get("efforts")
    return [v for v in raw if _valid(EFFORT_RE, v)] if isinstance(raw, list) else []


def public_catalog(rows):
    """Compact, credential-free model/harness list for orrery_status."""
    out = []
    for provider in _rows(rows):
        pid = provider.get("id")
        if not _valid(PROVIDER_RE, pid):
            continue
        models = []
        for model in _available_models(provider):
            harnesses = [{"id": h["id"], "efforts": _efforts(provider, model, h)}
                         for h in _harnesses(provider, model)]
            if harnesses:
                models.append({"id": model["id"], "harnesses": harnesses})
        if models:
            default = provider.get("default_model")
            out.append({"id": pid, "default_model": default if default in [m["id"] for m in models] else None,
                        "models": models})
    return out


def resolve(rows, provider_id, model_id, harness_id, effort):
    """Return exactly one catalog-backed model/harness and any private URL pin."""
    matches = [p for p in _rows(rows) if p.get("id") == provider_id]
    if len(matches) != 1:
        raise ValueError("provider is not uniquely available in the dashboard catalog")
    provider = matches[0]
    model_id = model_id or provider.get("default_model")
    if not valid_model_selector(model_id):
        raise ValueError("an explicit model is required for this provider")
    models = _available_models(provider)
    matches = [m for m in models if m["id"] == model_id]
    if len(matches) != 1:
        raise ValueError("model is unavailable or ambiguous in the dashboard catalog")
    model = matches[0]
    harnesses = _harnesses(provider, model)
    if harness_id is not None:
        harnesses = [h for h in harnesses if h["id"] == harness_id]
    elif len(harnesses) > 1:
        harnesses = [h for h in harnesses if h.get("default") is True]
    if len(harnesses) != 1:
        raise ValueError("harness is unavailable or ambiguous; choose an available harness")
    harness = harnesses[0]
    levels = _efforts(provider, model, harness)
    if effort is not None and effort not in levels:
        raise ValueError("effort is not available for this model and harness")
    if effort is None:
        if provider_id == "gemini":
            suffix = model_id.rpartition("-")[2]
            if suffix in levels:
                effort = suffix
            elif levels:
                default = provider.get("effort_default")
                if default not in levels:
                    raise ValueError("an explicit effort is required for this model")
                effort = default
        elif provider_id not in NATIVE_HARNESSES:
            default = harness.get("default_effort")
            if default in levels:
                effort = default
    if provider_id == "gemini" and effort is not None:
        family, _, suffix = model_id.rpartition("-")
        if suffix in levels:
            model_id = f"{family}-{effort}"
            if not any(m["id"] == model_id for m in models):
                raise ValueError("resolved Gemini effort variant is unavailable")
    payload = {"model": model_id}
    if provider_id not in NATIVE_HARNESSES:
        payload["harness"] = harness["id"]
        if provider.get("dynamic_models") is True and provider.get("model_source") != "opencode-go":
            index, key = model.get("url_index"), model.get("url_key")
            if type(index) is not int or index < 0 or not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ValueError("the dashboard did not supply a valid model connection pin")
            payload.update(url_index=index, url_key=key)
    if effort is not None:
        payload["effort"] = effort
    return payload, harness["id"]
