#!/usr/bin/env python3
"""Aggregate dedicated benchmark runs of coding agents from their own transcripts.

Input is a run manifest (see bench/README.md, "Agent run telemetry"). For every
run the transcript is bound to the stated session, read once with a size cap,
and reduced to counts, timings, token numbers and tool *names*. Message text,
tool arguments and file contents are never stored. A metric is a value, or
``null`` plus a reason code: unsupported|missing|truncated|unbound|ambiguous|invalid.

    python bench/agent_runs.py manifest.json [--json] [--out result.json]
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime
import json
import os
import re
import statistics
import stat
import sys

SCHEMA_VERSION = 1
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE = 16 * 1024 * 1024
MAX_MANIFEST = 4 * 1024 * 1024
MAX_RUNS = 5000
HARNESSES = ("claude-code", "codex", "agy")
REASONS = ("unsupported", "missing", "truncated", "unbound", "ambiguous", "invalid")
SESSION_ID = re.compile(r"[A-Za-z0-9-]{8,128}\Z")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
AGY_LOG = re.compile(r"transcript(?:_full)?\.jsonl\Z")
TOOL_NAME = re.compile(r"[A-Za-z0-9_.:\-]{1,80}\Z")
PILOT_BELOW = 3
SUBAGENT_FILE = re.compile(r"agent-[A-Za-z0-9_-]{1,128}\.jsonl\Z")
MAX_SUBAGENT_FILES = 256
CLAUDE_SPAWN = ("Agent", "Task")
SPAWN_TOOLS = frozenset(CLAUDE_SPAWN + ("spawn_agent", "spawn_agents"))
SCOPE_KEYS = ("model_requests", "tool_calls_total", "task_tool_calls", "coordination_tool_calls",
              "tool_calls_by_name", "api_error_count", "tool_cells")
COORDINATION_PREFIXES = ("mcp__orrery-mail__", "mcp__orrery_mail__", "agentstack.")
NESTED_TOOL = re.compile(r"\btools\.(\w{1,80})\(")
TOKEN_FIELDS = ("output", "output_incl_reasoning", "reasoning", "uncached_input", "cache_read", "cache_write",
               "cumulative_input", "max_context")
SUMMARY_METRICS = ("startup_seconds", "work_seconds", "tool_calls_total", "task_tool_calls", "coordination_tool_calls", "model_requests", "tool_errors", "api_error_count",
                   *("tokens." + name for name in TOKEN_FIELDS))
TOTAL_METRICS = frozenset(("tool_calls_total", "task_tool_calls", "coordination_tool_calls", "model_requests", "api_error_count",
                           *("tokens." + name for name in TOKEN_FIELDS)))
STR_FIELDS = ("run_id", "task_id", "condition", "execution_mode", "pair_id", "model", "effort", "agent_name", "session_id",
              "transcript_path", "workdir")
TIME_FIELDS = ("spawn_requested_at", "ready_at", "report_sent_at")
OUTCOME_INTS = ("tests_passed", "tests_total", "missing_changes", "extra_changes")


class ManifestError(ValueError):
    """The manifest as a whole cannot be used."""


def ok(value):
    return {"value": value, "reason": None}


def null(reason):
    assert reason in REASONS
    return {"value": None, "reason": reason}


def parse_time(value):
    """ISO-8601 with an explicit offset, as epoch seconds; otherwise None."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _int(value):
    return type(value) is int and value >= 0


# --------------------------------------------------------------------- manifest

def load_manifest(path, *, strict=False, fingerprint=False):
    if fingerprint and not strict:
        raise ManifestError("aggregate fingerprint requires strict JSON")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ManifestError("manifest is not a regular file")
            raw = handle.read(MAX_MANIFEST + 1)
    except OSError as error:
        raise ManifestError(f"cannot read manifest: {error.strerror}") from None
    if len(raw) > MAX_MANIFEST:
        raise ManifestError("manifest is too large")
    try:
        if not strict:
            return json.loads(raw)
        def unique_pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ManifestError("duplicate aggregate JSON key")
                result[key] = value
            return result
        def reject_constant(_value):
            raise ManifestError("nonfinite aggregate JSON value")
        parsed = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
        if fingerprint:
            import hashlib
            return parsed, hashlib.sha256(raw).hexdigest()
        return parsed
    except (ValueError, RecursionError):
        raise ManifestError("manifest is not valid JSON") from None


def validate_manifest(manifest):
    """Return normalized runs; raise ManifestError for structural problems.

    A bad individual run does not abort the file: it is returned with an
    ``errors`` list and every metric reported as ``invalid``.
    """
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError(f"manifest must be an object with schema_version {SCHEMA_VERSION}")
    runs = manifest.get("runs")
    if not isinstance(runs, list) or not runs or len(runs) > MAX_RUNS:
        raise ManifestError("manifest.runs must be a non-empty list")
    seen, result = set(), []
    for index, entry in enumerate(runs):
        errors = []
        if not isinstance(entry, dict):
            entry, errors = {}, ["run is not an object"]
        run = {"index": index}
        for name in STR_FIELDS:
            value = entry.get(name)
            required = name in ("run_id", "task_id", "condition", "model", "session_id", "transcript_path")
            if value is None and not required:
                run[name] = None
            elif isinstance(value, str) and value and len(value) <= 4096:
                run[name] = value
            else:
                run[name] = None
                errors.append(f"{name} must be a non-empty string" if required else f"{name} must be a string")
        harness = entry.get("harness")
        run["harness"] = harness if harness in HARNESSES else None
        if run["harness"] is None:
            errors.append("harness must be one of " + "|".join(HARNESSES))
        for name in ("order",):
            value = entry.get(name)
            run[name] = value if value is None or _int(value) else None
            if value is not None and not _int(value):
                errors.append(f"{name} must be a non-negative integer")
        run["concurrent"] = entry.get("concurrent") if type(entry.get("concurrent")) is bool else None
        if entry.get("concurrent") is not None and run["concurrent"] is None:
            errors.append("concurrent must be a boolean")
        for name in TIME_FIELDS:
            value = entry.get(name)
            run[name] = value
            if value is not None and parse_time(value) is None:
                errors.append(f"{name} must be ISO-8601 with a timezone offset")
        run["mail_wait"] = entry.get("mail_wait") if entry.get("mail_wait") is not None else []
        if not isinstance(run["mail_wait"], list) or any(
                not isinstance(span, dict) or parse_time(span.get("start")) is None
                or parse_time(span.get("end")) is None or parse_time(span["end"]) < parse_time(span["start"])
                for span in run["mail_wait"]):
            errors.append("mail_wait must be a list of {start,end} ISO-8601 spans with end >= start")
            run["mail_wait"] = []
        invalid = entry.get("invalid_metrics")
        if invalid is not None and (not isinstance(invalid, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or not v or len(v) > 200
                for k, v in invalid.items())):
            errors.append("invalid_metrics must map metric names to a reason string of at most 200 characters")
            invalid = None
        run["invalid_metrics"] = invalid or {}
        outcome = entry.get("outcome")
        if outcome is not None and (not isinstance(outcome, dict)
                                    or any(outcome.get(k) is not None and not _int(outcome.get(k)) for k in OUTCOME_INTS)
                                    or not isinstance(outcome.get("oracle_version", ""), str)):
            errors.append("outcome must hold non-negative integers and a string oracle_version")
            outcome = None
        run["outcome"] = outcome
        if run["run_id"] in seen:
            errors.append("duplicate run_id")
        seen.add(run["run_id"])
        if run["session_id"] and not SESSION_ID.fullmatch(run["session_id"]):
            errors.append("session_id has an unexpected shape")
        if run["transcript_path"] and not os.path.isabs(run["transcript_path"]):
            errors.append("transcript_path must be absolute")
        run["errors"] = errors
        result.append(run)
    return result


# ------------------------------------------------------------------ bounded read

class Reader:
    """One forward pass over a regular file, capped in total and per line."""

    def __init__(self, path, max_bytes):
        self.path, self.max_bytes = path, max_bytes
        self.size = 0
        self.truncated = False
        self.oversize_lines = 0
        self.bad_lines = 0
        self.partial_tail = False

    def records(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            raise FileNotFoundError(self.path) from None
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise FileNotFoundError(self.path)
        with os.fdopen(fd, "rb") as handle:
            remaining = self.max_bytes
            while True:
                line = handle.readline(min(MAX_LINE, remaining) + 1)
                if not line:
                    return
                complete = line.endswith(b"\n")
                if len(line) > remaining:
                    # Cap reached mid-file: the unread rest is unknown, not zero.
                    self.truncated = True
                    return
                remaining -= len(line)
                self.size += len(line)
                if not complete and len(line) > MAX_LINE:
                    self.oversize_lines += 1
                    while True:  # drain, still inside the total cap
                        rest = handle.readline(min(MAX_LINE, remaining) + 1)
                        if not rest or len(rest) > remaining:
                            self.truncated = self.truncated or bool(rest)
                            break
                        remaining -= len(rest)
                        self.size += len(rest)
                        if rest.endswith(b"\n"):
                            break
                    self.bad_lines += 1
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    if complete:
                        self.bad_lines += 1
                    else:
                        self.partial_tail = True
                    continue
                if isinstance(record, dict):
                    yield record
                else:
                    self.bad_lines += 1


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _tool(name):
    return name if isinstance(name, str) and TOOL_NAME.fullmatch(name) else "<other>"


# ------------------------------------------------------------------- collectors
# Each collector returns the same neutral dict:
#   bound (bool|reason str), first_request, last_assistant (epoch|None),
#   tools {name: n}, errors (int|None), usage [per-request dicts] | None,
#   requests (int|None), models [str], warnings [str], reasons {metric: code}

class Window:
    """Measured window: everything before the first inbound input that arrives after report_sent_at."""

    def __init__(self, cutoff):
        self.cutoff, self.closed, self.end_ts, self.excluded = cutoff, False, None, 0

    def outside(self, inbound, stamp):
        if not self.closed and inbound and self.cutoff is not None and stamp is not None and stamp > self.cutoff:
            self.closed, self.end_ts = True, stamp
        if self.closed:
            self.excluded += 1
        return self.closed

    def info(self):
        return {"closed": self.closed, "end_ts": self.end_ts, "excluded": self.excluded}


def _usage_row(input_, cached, written, output, reasoning=None):
    return {"input": input_, "cache_read": cached, "cache_write": written, "output": output,
            "reasoning": reasoning}


def collect_claude(reader, session_id, path, sub=False, cutoff=None, until=None):
    """Parent transcript, or (sub=True) one built-in subagent file of that session."""
    out = {"bound": True, "first_request": None, "last_assistant": None, "tools": {}, "errors": 0,
           "usage": None, "requests": 0, "models": [], "warnings": [], "reasons": {}, "api_errors": None,
           "window": {"closed": False, "end_ts": None, "excluded": 0}}
    if not sub and os.path.basename(path) != session_id + ".jsonl":
        out["bound"] = "unbound"
        out["warnings"].append("filename does not match session id")
        return out
    requests, seen_tools, seen_results, models = {}, set(), set(), set()
    api_errors = {}
    ambiguous = foreign = matched = 0
    first_identity = None
    api_first = assistant_first = None
    window = Window(None if sub else cutoff)
    for record in reader.records():
        kind = record.get("type")
        if window.closed:
            window.excluded += 1
            continue
        if kind == "user" and not sub and record.get("isSidechain") is not True:
            content = _mapping(record.get("message")).get("content")
            inbound = isinstance(content, str) or (isinstance(content, list) and any(
                not isinstance(b, dict) or b.get("type") != "tool_result" for b in content))
            if window.outside(inbound, parse_time(record.get("timestamp"))):
                continue
        if kind not in ("user", "assistant", "api-request"):
            continue
        if sub and until is not None:
            moment = parse_time(record.get("timestamp"))
            if moment is not None and moment >= until:
                window.excluded += 1
                continue
        if sub:
            # Every message record must be this session's own sidechain; one stranger voids the file.
            if record.get("sessionId") != session_id or (
                    record.get("isSidechain") is not True if kind != "api-request"
                    else record.get("isSidechain") is False):
                out["bound"] = "foreign"
                out["warnings"].append("subagent file holds records of another session or a non-sidechain")
                return out
        elif record.get("isSidechain") is True:
            continue
        if not sub and kind in ("user", "assistant") and first_identity is None and "sessionId" in record:
            first_identity = record["sessionId"]
        if record.get("sessionId") != session_id:
            foreign += 1
            continue
        matched += 1
        stamp = parse_time(record.get("timestamp"))
        message = _mapping(record.get("message"))
        if kind == "api-request":
            if stamp is not None and (api_first is None or stamp < api_first):
                api_first = stamp
        elif kind == "assistant":
            if message.get("model") == "<synthetic>":
                if record.get("isApiErrorMessage") is True:
                    label = record.get("error")
                    label = label if isinstance(label, str) and TOOL_NAME.fullmatch(label) else "<other>"
                    api_errors[label] = api_errors.get(label, 0) + 1
                continue
            if stamp is not None:
                assistant_first = stamp if assistant_first is None else min(assistant_first, stamp)
                out["last_assistant"] = stamp if out["last_assistant"] is None else max(out["last_assistant"], stamp)
            if isinstance(message.get("model"), str):
                models.add(message["model"][:80])
            content = message.get("content")
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    key = block.get("id") if isinstance(block.get("id"), str) else None
                    if key is not None and key in seen_tools:
                        continue
                    seen_tools.add(key)
                    name = _tool(block.get("name"))
                    out["tools"][name] = out["tools"].get(name, 0) + 1
            request = record.get("requestId")
            if not isinstance(request, str) or not request:
                ambiguous += 1
                continue
            raw_usage = message.get("usage")
            usage = _mapping(raw_usage)
            details = usage.get("output_tokens_details")
            entry = requests.setdefault(request, {})
            # Streaming records may omit a field. Explicit malformed evidence
            # cannot be repaired by another record's numeric value.
            for value, name in ((usage.get("input_tokens"), "input"),
                                (usage.get("cache_read_input_tokens"), "cache_read"),
                                (usage.get("cache_creation_input_tokens"), "cache_write"),
                                (usage.get("output_tokens"), "output"),
                                (_mapping(details).get("thinking_tokens"), "reasoning")):
                if ((raw_usage is not None and not isinstance(raw_usage, dict))
                        or (name == "reasoning" and details is not None and not isinstance(details, dict))
                        or (value is not None and not _int(value))):
                    entry[name] = None
                    out["reasons"]["raw_usage_" + name] = "invalid"
                elif _int(value) and entry.get(name, 0) is not None:
                    # Valid repeated observations retain their existing maximum.
                    entry[name] = max(entry.get(name, 0), value)
        else:
            content = message.get("content")
            for block in content if isinstance(content, list) else ():
                if (isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error") is True):
                    seen_results.add(block.get("tool_use_id") if isinstance(block.get("tool_use_id"), str) else object())
    if sub:
        pass
    elif first_identity is not None and first_identity != session_id or matched == 0:
        out["bound"] = "unbound"
        out["warnings"].append("transcript sessionId does not match the stated session")
        return out
    if sub and matched == 0:
        out["bound"] = "foreign"
        out["warnings"].append("subagent file has no records")
        return out
    if foreign:
        out["warnings"].append(f"foreign_session_records_ignored:{foreign}")
    out["window"] = window.info()
    out["first_request"] = api_first if api_first is not None else assistant_first
    out["first_request_source"] = "api-request" if api_first is not None else "first_assistant_record"
    out["models"] = sorted(models)
    out["errors"] = len(seen_results)
    out["api_errors"] = api_errors
    out["requests"] = len(requests)
    if ambiguous:
        out["reasons"].update(model_requests="ambiguous", tokens="ambiguous")
        out["warnings"].append(f"assistant_records_without_request_id:{ambiguous}")
    elif requests:
        out["usage"] = [_usage_row(r.get("input"), r.get("cache_read"), r.get("cache_write"), r.get("output"),
                                   r.get("reasoning"))
                        for r in requests.values()]
    else:
        out["reasons"].update(model_requests="missing", tokens="missing")
        out["warnings"].append("claude_request_observation_missing")
    return out


def collect_codex(reader, session_id, path, cutoff=None, until=None):
    out = {"bound": True, "first_request": None, "last_assistant": None, "tools": {}, "errors": None,
           "usage": [], "requests": 0, "models": [], "warnings": [], "reasons": {"tool_errors": "unsupported"},
           "window": {"closed": False, "end_ts": None, "excluded": 0}}
    out["tool_cells"] = 0
    window = Window(cutoff)
    first, seen_calls = True, set()
    previous = {}
    for record in reader.records():
        if first:
            first = False
            payload = _mapping(record.get("payload"))
            if record.get("type") != "session_meta" or payload.get("id") != session_id:
                out["bound"] = "unbound"
                out["warnings"].append("first line is not this session's session_meta")
                return out
            continue
        kind, payload = record.get("type"), _mapping(record.get("payload"))
        stamp = parse_time(record.get("timestamp"))
        inbound = (kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "user"
                   ) or (kind == "event_msg" and payload.get("type") in ("task_started", "user_message"))
        if window.outside(inbound, stamp):
            continue
        if kind == "event_msg" and payload.get("type") == "task_started" and out["first_request"] is None:
            out["first_request"], out["first_request_source"] = stamp, "task_started"
        elif kind == "response_item" and payload.get("type") in ("function_call", "custom_tool_call",
                                                                  "local_shell_call"):
            call = payload.get("call_id") if isinstance(payload.get("call_id"), str) else None
            if call is not None and call in seen_calls:
                continue
            seen_calls.add(call)
            name = _tool(payload.get("name") if payload.get("type") != "local_shell_call" else "local_shell")
            cell = payload.get("input")
            if payload.get("type") == "custom_tool_call" and name == "exec" and isinstance(cell, str):
                # Code-mode cell: JavaScript whose nested tools.<name>(...) calls are the real tool calls.
                out["tool_cells"] += 1
                for nested in NESTED_TOOL.findall(cell):
                    out["tools"][nested] = out["tools"].get(nested, 0) + 1
                continue
            out["tools"][name] = out["tools"].get(name, 0) + 1
        elif kind == "event_msg" and payload.get("type") == "token_count":
            info = _mapping(payload.get("info"))
            total = _mapping(info.get("total_token_usage"))
            cumulative = {k: total[k] for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                                                "output_tokens", "reasoning_output_tokens", "total_tokens")
                          if _int(total.get(k))}
            keys = previous.keys() & cumulative.keys()
            if not cumulative or (keys and not any(cumulative[k] > previous[k] for k in keys)):
                continue  # quota-only / repeated / regressed event: not a new request
            last = _mapping(info.get("last_token_usage"))
            source = last if _int(last.get("input_tokens")) and _int(last.get("output_tokens")) else None
            if source is None:  # derive from the cumulative difference
                source = {k: cumulative[k] - previous.get(k, 0) for k in cumulative
                          if k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
                                   "reasoning_output_tokens")
                          and (k in previous or not previous)}
            for k, v in cumulative.items():
                previous[k] = max(v, previous.get(k, 0))
            out["requests"] += 1
            out["last_assistant"] = stamp if stamp is not None else out["last_assistant"]
            row = _usage_row(source.get("input_tokens"), source.get("cached_input_tokens"),
                             source.get("cache_write_input_tokens"), source.get("output_tokens"),
                             source.get("reasoning_output_tokens"))
            row["codex"] = True
            out["usage"].append(row)
    out["window"] = window.info()
    if first:
        out["bound"] = "unbound"
        out["warnings"].append("empty transcript")
    elif not out["usage"]:
        out["reasons"]["model_requests"] = "missing"
        out["warnings"].append("codex_usage_missing")
    return out


def collect_agy(reader, session_id, path, cutoff=None, until=None):
    out = {"bound": True, "first_request": None, "last_assistant": None, "tools": {}, "errors": 0,
           "usage": [], "requests": 0, "models": [], "warnings": [],
           "reasons": {}, "window": {"closed": False, "end_ts": None, "excluded": 0}}
    steps, models, first, last = {}, set(), None, None
    for record in reader.records():
        index = record.get("step_index")
        if not _int(index):
            continue
        steps[index] = record  # later records for a step supersede earlier ones
    window, cut = Window(cutoff), None
    for index in sorted(steps):
        if window.outside(steps[index].get("type") == "USER_INPUT", parse_time(steps[index].get("created_at"))):
            cut = index
            break
    if cut is not None:
        window.excluded = sum(1 for i in steps if i >= cut)
        steps = {i: step for i, step in steps.items() if i < cut}
    out["window"] = window.info()
    planner_without_usage = 0
    for index in sorted(steps):
        step = steps[index]
        stamp = parse_time(step.get("created_at"))
        if stamp is not None:
            first = stamp if first is None else min(first, stamp)
        if step.get("source") == "MODEL" and step.get("status") == "ERROR":
            out["errors"] += 1
        if step.get("type") != "PLANNER_RESPONSE" or step.get("source") != "MODEL":
            continue
        if stamp is not None:
            last = stamp if last is None else max(last, stamp)
        if isinstance(step.get("model"), str):
            models.add(step["model"][:80])
        calls = step.get("tool_calls")
        for call in calls if isinstance(calls, list) else ():
            call = _mapping(call)
            name = _tool(call.get("name"))
            if name == "call_mcp_tool":  # name the MCP server and tool, as Claude's mcp__<server>__<tool> does
                args = _mapping(call.get("args"))
                server, tool = args.get("ServerName"), args.get("ToolName")
                if isinstance(server, str) and isinstance(tool, str) and TOOL_NAME.fullmatch(server) \
                        and TOOL_NAME.fullmatch(tool):
                    name = f"mcp__{server}__{tool}"
            out["tools"][name] = out["tools"].get(name, 0) + 1
        if not (_int(step.get("input_tokens")) and _int(step.get("output_tokens"))):
            planner_without_usage += 1
            continue
        out["requests"] += 1
        # input_tokens is the uncached remainder here: cache_read_tokens is reported separately.
        cache_read = step.get("cache_read_tokens")
        if cache_read is not None and not _int(cache_read):
            cache_read = None
            out["reasons"]["raw_usage_cache_read"] = "invalid"
        out["usage"].append(_usage_row(step["input_tokens"], cache_read, None, step["output_tokens"]))
    out["first_request"], out["last_assistant"] = first, last
    out["first_request_source"] = "first_step"
    out["models"] = sorted(models)
    if planner_without_usage:
        out["reasons"].update(model_requests="missing", tokens="missing")
        out["warnings"].append(f"planner_steps_without_usage:{planner_without_usage}")
    elif not out["usage"]:
        out["reasons"]["model_requests"] = "missing"
        out["warnings"].append("agy_usage_missing")
    return out


def check_agy_path(path, session_id, home):
    folder = os.path.join(home, ".gemini", "antigravity-cli", "brain", session_id, ".system_generated", "logs")
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    return (UUID.fullmatch(session_id) is not None and real == os.path.abspath(path)
            and os.path.dirname(real) == os.path.realpath(folder)
            and AGY_LOG.fullmatch(os.path.basename(real)) is not None)


COLLECTORS = {"claude-code": collect_claude, "codex": collect_codex, "agy": collect_agy}


# ---------------------------------------------------------------------- metrics

def _all_null(reason):
    metrics = {name: null(reason) for name in ("startup_seconds", "work_seconds", "mail_wait_seconds",
                                               "tool_calls_total", "model_requests", "tool_errors", "test_reruns", "api_retry_count",
                                               "api_error_count", "api_errors_by_type")}
    metrics["tool_calls_by_name"] = null(reason)
    metrics["tokens"] = {name: null(reason) for name in TOKEN_FIELDS}
    metrics["test_reruns"] = null("unsupported")
    return metrics


def _merge_wait(spans, lo, hi):
    clipped = sorted((max(a, lo), min(b, hi)) for a, b in spans if min(b, hi) > max(a, lo))
    total, end = 0.0, None
    for a, b in clipped:
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def _tokens(collected):
    """Token metrics from provider usage evidence only; never estimated."""
    reason = collected["reasons"].get("tokens")
    rows = collected["usage"]
    if reason or not rows:
        return {name: null(reason or "missing") for name in TOKEN_FIELDS}
    harness = collected["harness"]

    def column(key):
        values = [row.get(key) for row in rows]
        return None if any(v is None for v in values) else values
    out_, in_, cr, cw = column("output"), column("input"), column("cache_read"), column("cache_write")
    # Every harness reports `output` with reasoning/thinking already inside it (Claude:
    # thinking billed in output_tokens, thinking_tokens is a subset; Codex: reasoning_output_tokens
    # is a subset, total = input + output; agy: no separate thinking count exists in the logs, so
    # inclusion is an assumption). `reasoning` is the separately reported subset, where one exists.
    reasoning = None if harness == "agy" else column("reasoning")
    if harness == "codex":
        # Codex input_tokens already includes cached (and cache-write) input.
        uncached = None if in_ is None or cr is None else [
            i - c - (w or 0) for i, c, w in zip(in_, cr, cw or [0] * len(in_))]
        context = in_
    else:
        uncached = in_
        # agy has no cache-write concept in its logs: context is input + cache read.
        cw_part = [0] * len(rows) if harness == "agy" else cw
        context = None if None in (in_, cr, cw_part) else [a + b + c for a, b, c in zip(in_, cr, cw_part)]
    results = {"output": out_, "output_incl_reasoning": out_, "reasoning": reasoning, "uncached_input": uncached, "cache_read": cr, "cache_write": cw,
               "cumulative_input": None if context is None else sum(context),
               "max_context": None if context is None else max(context)}
    # Malformed observed fields invalidate only their own dependent metrics;
    # missing fields still use the existing missing/unsupported distinction.
    dependencies = {
        "output": ("output",), "output_incl_reasoning": ("output",),
        "reasoning": ("reasoning",), "uncached_input": ("input",),
        "cache_read": ("cache_read",), "cache_write": ("cache_write",),
        "cumulative_input": ("input", "cache_read", "cache_write"),
        "max_context": ("input", "cache_read", "cache_write"),
    }
    metrics = {}
    for name in TOKEN_FIELDS:
        value = results[name]
        if harness in ("claude-code", "agy") and any(
                collected["reasons"].get("raw_usage_" + field) == "invalid" for field in dependencies.get(name, ())):
            metrics[name] = null("invalid")
        elif value is None:
            metrics[name] = null("unsupported" if harness == "agy" and name in ("cache_write", "reasoning")
                                 else "missing")
        else:
            metrics[name] = ok(sum(value) if isinstance(value, list) else value)
    return metrics


def _scope_metrics(c):
    """Request, tool, API-error and token metrics for one (merged) collection."""
    reasons = c["reasons"]
    coordination = sum(n for name, n in c["tools"].items() if name.startswith(COORDINATION_PREFIXES))
    out = {"tool_calls_total": ok(sum(c["tools"].values())),
           "task_tool_calls": ok(sum(c["tools"].values()) - coordination),
           "coordination_tool_calls": ok(coordination),
           "tool_calls_by_name": ok(dict(sorted(c["tools"].items()))),
           "tool_cells": ok(c["tool_cells"]) if c.get("tool_cells") is not None else null("unsupported"),
           "model_requests": null(reasons["model_requests"]) if "model_requests" in reasons else ok(c["requests"])}
    if c.get("api_errors") is None:
        out["api_error_count"] = out["api_errors_by_type"] = null("unsupported")
    else:
        out["api_error_count"] = ok(sum(c["api_errors"].values()))
        out["api_errors_by_type"] = ok(dict(sorted(c["api_errors"].items())))
    out["tokens"] = _tokens(c)
    return out


def _scope_null(reason):
    out = {key: null(reason) for key in SCOPE_KEYS + ("api_errors_by_type",)}
    out["tokens"] = {name: null(reason) for name in TOKEN_FIELDS}
    return out


def _merge(parts, harness):
    rows, tools, errors, requests, reasons = [], {}, {}, 0, {}
    for c in parts:
        rows += c["usage"] or []
        requests += c["requests"]
        for name, n in c["tools"].items():
            tools[name] = tools.get(name, 0) + n
        for name, n in (c.get("api_errors") or {}).items():
            errors[name] = errors.get(name, 0) + n
        reasons.update(c["reasons"])
    return {"usage": rows, "tools": tools, "api_errors": errors, "requests": requests, "reasons": reasons,
            "harness": harness}


def collect_claude_subagents(path, session_id, max_bytes, until=None):
    """Built-in subagent files of one session: <dir>/<sid>/subagents/agent-*.jsonl, strictly bound."""
    result = {"collected": [], "ignored": 0, "problem": None, "warnings": []}
    folder = os.path.join(os.path.dirname(path), session_id, "subagents")
    try:
        for part in (os.path.dirname(folder), folder):
            if not stat.S_ISDIR(os.lstat(part).st_mode):
                raise NotADirectoryError(part)
        entries = sorted((entry for entry in os.scandir(folder) if SUBAGENT_FILE.fullmatch(entry.name)),
                         key=lambda entry: entry.name)
    except FileNotFoundError:
        return result  # no subagents were spawned
    except OSError:
        result["ignored"] = 1
        result["warnings"].append("subagent directory is not a plain directory; ignored")
        return result
    if len(entries) > MAX_SUBAGENT_FILES:
        entries = entries[:MAX_SUBAGENT_FILES]
        result["problem"] = "truncated"
    for entry in entries:
        reader = Reader(entry.path, max_bytes)
        try:
            if not entry.is_file(follow_symlinks=False):
                raise FileNotFoundError(entry.path)
            collected = collect_claude(reader, session_id, entry.path, sub=True, until=until)
        except FileNotFoundError:
            result["ignored"] += 1
            result["warnings"].append("subagent entry is not a regular file; ignored")
            continue
        if collected["bound"] != True:  # noqa: E712 - foreign session / non-sidechain: ignored
            result["ignored"] += 1
            result["warnings"].append("subagent_file_ignored_foreign")
            continue
        if reader.truncated or reader.partial_tail:
            result["problem"] = "truncated"
        elif reader.bad_lines and result["problem"] is None:
            result["problem"] = "invalid"
        result["collected"].append(collected)
    return result


def _nothing(result, reason):
    result["metrics"] = _all_null(reason)
    result.setdefault("window", None)
    result["subagents"] = None
    result["total_including_subagents"] = _scope_null(reason)
    result["scope"] = {"total": "unavailable", "subagent_files": None}
    return result


def _subagent_scope(collected, parent, harness, path, sid, max_bytes, warnings, result=None):
    """(subagents, total_including_subagents, scope) next to the parent-only metrics."""
    spawned = sum(collected["tools"].get(name, 0) for name in (CLAUDE_SPAWN if harness == "claude-code" else SPAWN_TOOLS))
    if harness != "claude-code":
        if spawned:
            warnings.append("subagent_scope_unsupported")
            return None, _scope_null("unsupported"), {"total": "unavailable", "subagent_files": None}
        return None, parent, {"total": "parent_only", "subagent_files": None}
    found = collect_claude_subagents(path, sid, max_bytes, until=collected["window"]["end_ts"])
    if result is not None:
        result["window"]["records_excluded_after_window"] += sum(c["window"]["excluded"] for c in found["collected"])
    warnings += found["warnings"]
    files = found["collected"]
    for c in files:
        c["harness"] = harness
        warnings += c["warnings"]
    sub_merged = _merge(files, harness)
    subagents = {"files": len(files), "ignored_files": found["ignored"], **_scope_metrics(sub_merged)}
    if found["problem"]:
        warnings.append(f"subagent_files_{found['problem']}")
        return subagents, _scope_null(found["problem"]), {"total": "unavailable", "subagent_files": len(files)}
    if spawned and not files:
        warnings.append("subagent_files_missing")
        return subagents, _scope_null("missing"), {"total": "unavailable", "subagent_files": 0}
    total = _scope_metrics(_merge([collected] + files, harness))
    return subagents, total, {"total": "including_subagents" if files else "parent_only",
                              "subagent_files": len(files)}


def analyze_run(run, *, home, max_bytes=MAX_BYTES):
    result = {key: run[key] for key in ("run_id", "task_id", "condition", "order", "pair_id", "concurrent",
                                        "model", "harness", "effort", "agent_name", "session_id",
                                        "transcript_path", "workdir", "execution_mode")}
    result["outcome"] = run["outcome"]
    result["success"] = _success(run["outcome"])
    result["errors"], result["warnings"] = list(run["errors"]), []
    result["binding"] = {"status": "invalid" if run["errors"] else "unchecked", "reason": None}
    if run["errors"]:
        return _nothing(result, "invalid")
    path, sid, harness = run["transcript_path"], run["session_id"], run["harness"]

    def refuse(status, reason, why):
        result["binding"] = {"status": status, "reason": why}
        return _nothing(result, reason)
    if harness == "agy" and not check_agy_path(path, sid, home):
        return refuse("unbound", "unbound", "agy transcript path is not brain/<session>/.system_generated/logs")
    reader = Reader(path, max_bytes)
    try:
        collected = COLLECTORS[harness](reader, sid, path, cutoff=parse_time(run["report_sent_at"]))
    except FileNotFoundError:
        return refuse("missing", "missing", "transcript is missing or not a regular file")
    if collected["bound"] is not True:
        return refuse("unbound", "unbound", collected["warnings"][0] if collected["warnings"] else "unbound")
    collected["harness"] = harness
    if (reader.truncated or reader.partial_tail) and not collected["window"]["closed"]:
        why = "size cap reached" if reader.truncated else "final line is incomplete"
        result["binding"] = {"status": "bound", "reason": None}
        _nothing(result, "truncated")
        result["warnings"].append("truncated: " + why)
        result["transcript"] = {"bytes_read": reader.size, "bad_lines": reader.bad_lines}
        return result
    result["binding"] = {"status": "bound", "reason": None}
    win = collected["window"]
    result["window"] = {
        "end_rule": ("first_inbound_input_after_report_sent_at" if win["closed"] else
                     "whole_transcript:no_inbound_input_after_report" if run["report_sent_at"] else
                     "whole_transcript:no_report_sent_at"),
        "records_excluded_after_window": win["excluded"]}
    result["transcript"] = {"bytes_read": reader.size, "bad_lines": reader.bad_lines,
                            "observed_models": collected["models"],
                            "first_request_source": collected.get("first_request_source")}
    result["warnings"] += collected["warnings"]
    if reader.bad_lines:
        result["warnings"].append(f"bad_json_lines:{reader.bad_lines}")
    reasons = collected["reasons"]
    metrics = {}
    spawn, ready, report = (parse_time(run[k]) for k in TIME_FIELDS)
    begin = collected["first_request"]
    end = report if report is not None else collected["last_assistant"]
    if spawn is None or begin is None:
        metrics["startup_seconds"] = null("missing")
    elif begin < spawn:
        metrics["startup_seconds"] = null("invalid")
    else:
        metrics["startup_seconds"] = ok(round(begin - spawn, 3))
    waits = [(parse_time(s["start"]), parse_time(s["end"])) for s in run["mail_wait"]]
    if begin is None or end is None:
        metrics["work_seconds"] = null("missing")
        metrics["mail_wait_seconds"] = null("missing")
    elif end < begin:
        metrics["work_seconds"] = metrics["mail_wait_seconds"] = null("invalid")
    else:
        waited = _merge_wait(waits, begin, end)
        metrics["mail_wait_seconds"] = ok(round(waited, 3))
        metrics["work_seconds"] = ok(round(end - begin - waited, 3))
    result["timing"] = {"work_start_source": collected.get("first_request_source"),
                        "work_end_source": "report_sent_at" if report is not None else "last_assistant_record",
                        "spawn_to_ready_seconds": round(ready - spawn, 3)
                        if ready is not None and spawn is not None and ready >= spawn else None}
    scope = _scope_metrics(collected)
    metrics["tool_errors"] = null(reasons["tool_errors"]) if "tool_errors" in reasons or collected["errors"] is None \
        else ok(collected["errors"])
    metrics["test_reruns"] = null("unsupported")
    # Claude records only the final, post-retry failure as a synthetic assistant
    # record with an `error` enum; retries themselves are not logged anywhere.
    metrics["api_retry_count"] = null("unsupported")
    metrics.update(scope)
    result["metrics"] = metrics  # scope: parent transcript only
    result["subagents"], result["total_including_subagents"], result["scope"] = _subagent_scope(
        collected, scope, harness, path, sid, max_bytes, result["warnings"], result)
    for name, why in run["invalid_metrics"].items():  # operator-declared: measurement known to be unusable
        hit = False
        for node in (metrics, result["total_including_subagents"]):
            if isinstance(node, dict) and name in node:
                node[name] = {"value": None, "reason": "invalid", "detail": why}
                hit = True
        if not hit:
            result["warnings"].append(f"invalid_metrics names an unknown metric: {name[:40]}")
    return result


def _success(outcome):
    if not outcome or not _int(outcome.get("tests_total")) or not _int(outcome.get("tests_passed")):
        return None
    return (outcome["tests_total"] > 0 and outcome["tests_passed"] == outcome["tests_total"]
            and outcome.get("missing_changes", 0) == 0 and outcome.get("extra_changes", 0) == 0)


# ------------------------------------------------------------------ aggregation

def _value(run, name):
    node = run["total_including_subagents"] if name in TOTAL_METRICS else run["metrics"]
    for part in name.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node.get("value") if isinstance(node, dict) else None


def summarize(results):
    groups = {}
    for run in results:
        key = (run["model"], run["task_id"], run["condition"])
        groups.setdefault(key, []).append(run)
    out = []
    for (model, task, condition), runs in sorted(groups.items(), key=lambda item: tuple(map(str, item[0]))):
        stats = {}
        for name in SUMMARY_METRICS:
            values = [v for v in (_value(r, name) for r in runs) if isinstance(v, (int, float))]
            stats[name] = ({"n": len(values), "median": statistics.median(values), "min": min(values),
                            "max": max(values)} if values else {"n": 0, "median": None, "min": None, "max": None})
        outcomes = [r["success"] for r in runs if r["success"] is not None]
        out.append({"model": model, "task_id": task, "condition": condition, "n": len(runs),
                    "execution_modes": dict(sorted(collections.Counter(
                        str(r["execution_mode"] or "-") for r in runs).items())),
                    "status": "ok" if len(runs) >= PILOT_BELOW else "pilot/insufficient",
                    "concurrent_runs": sum(1 for r in runs if r["concurrent"]),
                    "oracle_success": {"passed": sum(outcomes), "judged": len(outcomes)},
                    "scope": {kind: sum(1 for r in runs if r["scope"]["total"] == kind)
                              for kind in ("including_subagents", "parent_only", "unavailable")},
                    "metrics": stats})
    return out


def analyze_manifest(manifest, *, home=None, max_bytes=MAX_BYTES, execution_mode=None):
    runs = validate_manifest(manifest)
    if execution_mode is not None:
        runs = [run for run in runs if run["execution_mode"] == execution_mode]
    home = os.path.abspath(home or os.path.expanduser("~"))
    results = [analyze_run(run, home=home, max_bytes=max_bytes) for run in runs]
    return {"schema_version": SCHEMA_VERSION, "runs": results, "groups": summarize(results),
            "pairs": pair_deltas(results)}


def pair_deltas(results):
    """Within-pair deltas (second label minus first, labels sorted) for pairs of exactly two conditions."""
    pairs, skipped = {}, []
    for run in results:
        if run["pair_id"] is not None:
            pairs.setdefault((run["model"], run["task_id"], run["pair_id"]), []).append(run)
    items = []
    for (model, task, pair_id), runs in sorted(pairs.items(), key=lambda item: tuple(map(str, item[0]))):
        conditions = sorted({r["condition"] for r in runs})
        if len(runs) != 2 or len(conditions) != 2:
            skipped.append({"model": model, "task_id": task, "pair_id": pair_id,
                            "reason": f"need exactly two runs of two conditions, got {len(runs)} runs / {len(conditions)} conditions"})
            continue
        first, second = (next(r for r in runs if r["condition"] == c) for c in conditions)
        deltas = {}
        for name in SUMMARY_METRICS:
            a, b = _value(first, name), _value(second, name)
            numeric = isinstance(a, (int, float)) and isinstance(b, (int, float))
            deltas[name] = b - a if numeric else None
        items.append({"model": model, "task_id": task, "pair_id": pair_id, "labels": conditions,
                      "execution_mode": first["execution_mode"] if first["execution_mode"] == second["execution_mode"] else None,
                      "deltas": deltas})
    medians = []
    by_cell = {}
    for item in items:
        by_cell.setdefault((item["model"], item["task_id"], tuple(item["labels"])), []).append(item)
    for (model, task, labels), group in sorted(by_cell.items(), key=lambda kv: tuple(map(str, kv[0]))):
        metrics = {}
        for name in SUMMARY_METRICS:
            values = [i["deltas"][name] for i in group if i["deltas"][name] is not None]
            metrics[name] = {"n": len(values), "median": statistics.median(values) if values else None}
        medians.append({"model": model, "task_id": task, "labels": list(labels), "n_pairs": len(group),
                        "delta": f"{labels[1]} - {labels[0]}", "metrics": metrics})
    return {"items": items, "medians": medians, "skipped": skipped}


def _fmt(stat):
    if not stat or stat["n"] == 0:
        return "-"
    def num(x):
        return f"{x:.1f}" if isinstance(x, float) and not x.is_integer() else f"{int(x)}"
    return f"{num(stat['median'])} [{num(stat['min'])}-{num(stat['max'])}]"


def _scope_note(group):
    scope = group["scope"]
    parts = [f"{scope[kind]}/{group['n']} {label}" for kind, label in (
        ("including_subagents", "incl.sub"), ("parent_only", "parent-only"), ("unavailable", "total n/a"))
        if scope[kind]]
    return "scope " + ", ".join(parts)


def _mode_note(group):
    modes = group["execution_modes"]
    return "modes " + " ".join(f"{m}:{n}" for m, n in modes.items()) if set(modes) != {"-"} else ""


def render_table(result):
    columns = (("startup_seconds", "startup s"), ("work_seconds", "work s"), ("task_tool_calls", "task tools"),
               ("model_requests", "reqs"), ("tool_errors", "tool err"), ("tokens.output", "out tok"),
               ("tokens.max_context", "max ctx"), ("tokens.cumulative_input", "cum in"), ("api_error_count", "api err"))
    header = ["model", "task", "condition", "n", "ok"] + [title for _, title in columns] + ["note"]
    rows = [header]
    for group in result["groups"]:
        judged = group["oracle_success"]
        rows.append([str(group["model"]), str(group["task_id"]), str(group["condition"]), str(group["n"]),
                     f"{judged['passed']}/{judged['judged']}"] + [_fmt(group["metrics"][m]) for m, _ in columns]
                    + [" ".join(filter(None, ["PILOT n<%d" % PILOT_BELOW if group["status"] != "ok" else "", _scope_note(group), _mode_note(group)]))])
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    lines.append("tools/reqs/tokens/api err use total_including_subagents (runs whose total is n/a have no value). "
                 "cells: median [min-max] over runs with a value; '-' = no run had one. "
                 "Runs with a null (non-unsupported) metric: " + str(sum(1 for r in result["runs"] if any(
                     v["value"] is None and v["reason"] != "unsupported" for v in r["metrics"].values() if "value" in v))))
    for cell in result["pairs"]["medians"]:
        shown = ", ".join(f"{title} {_fmt_delta(cell['metrics'][m])}" for m, title in (
            ("work_seconds", "work s"), ("task_tool_calls", "task tools"), ("model_requests", "reqs"),
            ("tokens.output_incl_reasoning", "out tok"), ("tokens.max_context", "max ctx")))
        lines.append(f"pairs {cell['model']} {cell['task_id']} ({cell['delta']}, n={cell['n_pairs']}): "
                     f"median delta {shown}")
    return "\n".join(lines)


def _fmt_delta(stat):
    return "-" if stat["n"] == 0 else f"{stat['median']:+g} (n={stat['n']})"


def write_json(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


# -------------------------------------------------------- supplied aggregates
AGGREGATE_SCHEMA = "paired_agent_usage_v1"
AGGREGATE_COHORT_SCHEMA = "paired_agent_usage_v2"
AGGREGATE_PHASES = ("A", "B", "C1", "C2", "C3", "D")
AGGREGATE_TRANSITIONS = tuple(zip(AGGREGATE_PHASES, AGGREGATE_PHASES[1:]))
AGGREGATE_CUMULATIVE = (("B", "C2"), ("B", "C3"), ("B", "D"))
AGGREGATE_RECREATED_TRANSITIONS = (("B-recreated", "C1"), *AGGREGATE_TRANSITIONS[2:])
AGGREGATE_RECREATED_CUMULATIVE = tuple(("B-recreated", end) for _, end in AGGREGATE_CUMULATIVE)
# Expected actual routes for an adjacent intervention, and observed ineligible routes.
AGGREGATE_EXPOSURE_ROUTES = {
    "C1": (("ordinary_long_preview_2000", "ordinary_long_preview_256"),
           ("short_complete", "embedded_no_task_mail", "metadata_only", "body_disabled")),
    "C2": (("broad_fetch_full_target", "exact_id_fetch_full_target"),
           ("complete_notice_no_fetch", "embedded_no_task_mail", "known_no_exact_target", "already_exact_fetch")),
    "C3": (("parentless_known_full_descriptions", "parentless_known_compact_descriptions"),
           ("narrow_surface", "known_unmatched_description")),
}
AGGREGATE_METRICS = ("request_observations", "physical_requests", "input_tokens",
                     "cache_read_tokens", "cache_write_recorded_tokens",
                     "cache_write_provider_tokens", "output_tokens")
AGGREGATE_SHARED = ("fixture_sha256", "oracle_sha256", "settings_sha256",
                    "account_sha256", "collector_sha256", "prompt_sha256", "window_sha256")
AGGREGATE_PER_RUN = ("run_sha256", "launch_sha256", "session_sha256",
                     "source_sha256", "effective_tools_sha256",
                     "effective_context_sha256", "revision_sha256")
AGGREGATE_ENUMS = {
    "origin": ("synthetic", "authorized_aggregate"),
    "source_status": ("complete", "incomplete", "unknown"),
    "surface": ("direct_parentless", "direct_narrow", "bridge_narrow", "unknown"),
    "scope": ("parent_only", "including_subagents", "unknown"),
    "cache_stratum": ("cold", "warm", "unknown"),
    "request_basis": ("physical_receipts", "claude_request_ids", "codex_usage_advances",
                      "agy_planner_steps", "unknown"),
    "provider_write_basis": ("provider_usage_receipts", "unknown"),
    "input_basis": ("includes_cache", "uncached", "raw_provider", "unknown"),
    "output_basis": ("includes_reasoning", "raw_provider", "unknown"),
    "start_source": ("api-request", "first_assistant_record", "task_started",
                     "first_step", "provider_receipt", "unknown"),
}
AGGREGATE_NULL_REASONS = (*REASONS, "unverified", "not_measured")
_AGGREGATE_LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")
_AGGREGATE_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _aggregate_shape(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise ManifestError("aggregate report has an invalid object shape")


def _aggregate_count(value):
    _aggregate_shape(value, ("value", "reason"))
    number, reason = value["value"], value["reason"]
    if number is None:
        if type(reason) is not str or reason not in AGGREGATE_NULL_REASONS:
            raise ManifestError("aggregate missing metric needs a fixed reason")
    elif not (_int(number) and number <= 2**53 - 1 and reason is None):
        raise ManifestError("aggregate metric must be an exact nonnegative count or null")


def _aggregate_cohort(cohort):
    _aggregate_shape(cohort, ("id", "baseline"))
    if (type(cohort["id"]) is not str or not _AGGREGATE_DIGEST.fullmatch(cohort["id"])
            or cohort["baseline"] not in ("historical", "recreated")):
        raise ManifestError("aggregate cohort declaration is invalid")


def _aggregate_arm(arm, phase, *, cohort=None):
    if arm is None:
        return
    fields = ("phase", "harness", "model", "effort", "provenance", "quality", "metrics", *AGGREGATE_ENUMS)
    _aggregate_shape(arm, fields if cohort is None else (*fields, "cohort"))
    if cohort is not None:
        _aggregate_cohort(arm["cohort"])
        if arm["cohort"] != cohort:
            raise ManifestError("aggregate arm belongs to a different cohort")
    if arm["phase"] != phase or arm["harness"] not in HARNESSES:
        raise ManifestError("aggregate phase or harness is invalid")
    for key in ("model", "effort"):
        value = arm[key]
        if value is not None and (type(value) is not str or not _AGGREGATE_LABEL.fullmatch(value)):
            raise ManifestError("aggregate model/effort label is invalid")
    for key, choices in AGGREGATE_ENUMS.items():
        if type(arm[key]) is not str or arm[key] not in choices:
            raise ManifestError("aggregate evidence definition is invalid")
    observed_basis = {"claude-code": "claude_request_ids", "codex": "codex_usage_advances",
                      "agy": "agy_planner_steps"}[arm["harness"]]
    if arm["request_basis"] not in (observed_basis, "physical_receipts", "unknown"):
        raise ManifestError("aggregate request basis does not match harness")
    proof = arm["provenance"]
    _aggregate_shape(proof, (*AGGREGATE_SHARED, *AGGREGATE_PER_RUN))
    for value in proof.values():
        if value is not None and (type(value) is not str or not _AGGREGATE_DIGEST.fullmatch(value)):
            raise ManifestError("aggregate provenance must be an opaque digest or null")
    metrics = arm["metrics"]
    _aggregate_shape(metrics, AGGREGATE_METRICS)
    for value in metrics.values():
        _aggregate_count(value)
    if (arm["request_basis"] != "physical_receipts"
            and metrics["physical_requests"]["value"] is not None):
        raise ManifestError("request observations do not prove physical requests")
    if (arm["request_basis"] == "physical_receipts"
            and all(metrics[key]["value"] is not None for key in
                    ("physical_requests", "request_observations"))
            and metrics["physical_requests"]["value"] != metrics["request_observations"]["value"]):
        raise ManifestError("physical request observations conflict")
    if metrics["cache_write_provider_tokens"]["value"] is not None and (
            arm["provider_write_basis"] != "provider_usage_receipts"
            or arm["source_status"] != "complete" or proof["source_sha256"] is None):
        raise ManifestError("provider cache write needs declared provider usage receipts")
    quality = arm["quality"]
    _aggregate_shape(quality, ("tests_passed", "tests_total", "missing_changes",
                               "extra_changes", "unknown_hold", "oracle_confirmed"))
    for key in ("tests_passed", "tests_total", "missing_changes", "extra_changes"):
        if quality[key] is not None and not (_int(quality[key]) and quality[key] <= 2**53 - 1):
            raise ManifestError("aggregate quality count is invalid")
    if (quality["tests_passed"] is not None and quality["tests_total"] is not None
            and quality["tests_passed"] > quality["tests_total"]):
        raise ManifestError("aggregate quality counts conflict")
    if (quality["unknown_hold"] is not None and type(quality["unknown_hold"]) is not bool
            or type(quality["oracle_confirmed"]) is not bool):
        raise ManifestError("aggregate quality witness is invalid")


def _aggregate_pair_status(before, after, after_phase):
    if after_phase == "C3":
        if before is not None and after is not None and before["surface"] != after["surface"]:
            return "hold_incomparable"
        surface = (after or before or {}).get("surface")
        if surface in ("direct_narrow", "bridge_narrow"):
            return "not_applicable"
    if before is None or after is None:
        return "not_measured"
    if after_phase == "D":
        return "hold_native_unimplemented"
    if any(arm["source_status"] != "complete" for arm in (before, after)):
        return "hold_source_incomplete"
    # Unverified provider write is an unavailable metric, not a reason to
    # suppress otherwise comparable observed counts. Compare its basis below.
    common = ("harness", "model", "effort", *(k for k in AGGREGATE_ENUMS if k != "provider_write_basis"))
    if any(before[k] is None or after[k] is None or before[k] == "unknown"
           or after[k] == "unknown" for k in common):
        return "hold_missing_provenance"
    if any(before[k] != after[k] for k in common):
        return "hold_incomparable"
    a, b = before["provenance"], after["provenance"]
    if any(value is None for proof in (a, b) for value in proof.values()):
        return "hold_missing_provenance"
    if any(a[key] != b[key] for key in AGGREGATE_SHARED):
        return "hold_incomparable"
    if any(a[key] == b[key] for key in ("run_sha256", "launch_sha256", "session_sha256")):
        return "hold_reused_run"
    for arm in (before, after):
        if arm["quality"] != {"tests_passed": 7, "tests_total": 7, "missing_changes": 0,
                              "extra_changes": 0, "unknown_hold": True, "oracle_confirmed": True}:
            return "hold_quality"
    return "synthetic_comparable" if before["origin"] == "synthetic" else "supplied_comparable"


def _aggregate_stage_exposure(exposure, phase, before, after):
    """Validate caller-declared route evidence, not the underlying provider receipts."""
    if exposure is None:
        return "hold_exposure_unknown", None
    _aggregate_shape(exposure, ("before", "after"))
    expected, ineligible = AGGREGATE_EXPOSURE_ROUTES[phase]
    witnesses, public = [], {}
    for key, arm in (("before", before), ("after", after)):
        witness = exposure[key]
        witnesses.append(witness)
        if witness is None:
            public[key] = None
            continue
        if arm is None:
            raise ManifestError("aggregate exposure has no measured arm")
        _aggregate_shape(witness, ("status", "route", "subject_sha256", "witness_sha256"))
        if (witness["status"] not in ("eligible", "verified", "not_applicable", "unknown")
                or witness["route"] not in (*expected, *ineligible, "unknown")):
            raise ManifestError("aggregate exposure declaration is invalid")
        if phase == "C3":
            if arm["surface"] in ("direct_narrow", "bridge_narrow") and (
                    witness["status"] == "verified" or witness["route"] == "known_unmatched_description"):
                raise ManifestError("aggregate exposure conflicts with narrow surface")
            if arm["surface"] == "direct_parentless" and witness["route"] == "narrow_surface":
                raise ManifestError("aggregate exposure conflicts with parentless surface")
        for field in ("subject_sha256", "witness_sha256"):
            value = witness[field]
            if value is not None and (type(value) is not str or not _AGGREGATE_DIGEST.fullmatch(value)):
                raise ManifestError("aggregate exposure digest is invalid")
        public[key] = {"status": witness["status"], "route": witness["route"],
                       "missing_evidence": witness["subject_sha256"] is None or witness["witness_sha256"] is None}
    if any(w is None or w["status"] in ("eligible", "unknown") or w["route"] == "unknown"
           or w["subject_sha256"] is None or w["witness_sha256"] is None for w in witnesses):
        return "hold_exposure_unknown", public
    a, b = witnesses
    if a["subject_sha256"] != b["subject_sha256"] or a["witness_sha256"] == b["witness_sha256"]:
        return "hold_exposure_mismatch", public
    if a["status"] == b["status"] == "verified" and (a["route"], b["route"]) == expected:
        return "verified", public
    if a["status"] == b["status"] == "not_applicable" and a["route"] == b["route"] and a["route"] in ineligible:
        return "not_applicable", public
    return "hold_exposure_mismatch", public


def _remember_cohort_arm(cohort, phase, arm, arms, evidence):
    # One cohort is one matched series. Reusing an endpoint is allowed only
    # when the entire arm (including its absence) agrees across contrasts.
    key = (cohort["id"], phase)
    if key in arms and arms[key] != arm:
        raise ManifestError("conflicting aggregate cohort phase")
    arms[key] = arm
    if arm is None:
        return
    known = evidence.setdefault(cohort["id"], {})
    common = ("harness", "model", "effort",
              *(k for k in AGGREGATE_ENUMS if k not in ("source_status", "provider_write_basis")))
    shared = {k: arm[k] for k in common}
    shared.update({k: arm["provenance"][k] for k in AGGREGATE_SHARED})
    for field, value in shared.items():
        if value is None or value == "unknown":
            continue
        if field in known and known[field] != value:
            raise ManifestError("incompatible aggregate cohort evidence")
        known[field] = value


def analyze_aggregate_report(manifest):
    """Compare explicitly supplied anonymous arms, never open a transcript.

    Source identities, verification flags and digests are declarations from the
    caller, not independently authenticated provider receipts or billed usage.
    """
    _aggregate_shape(manifest, ("schema", "pairs"))
    pairs = manifest["pairs"]
    schema = manifest["schema"]
    if schema not in (AGGREGATE_SCHEMA, AGGREGATE_COHORT_SCHEMA) or type(pairs) is not list or not 1 <= len(pairs) <= MAX_RUNS:
        raise ManifestError("aggregate report schema or pair count is invalid")
    cohort_mode = schema == AGGREGATE_COHORT_SCHEMA
    result, seen_pairs = [], set()
    seen_identities = {key: {} for key in ("run_sha256", "launch_sha256", "session_sha256")}
    aliases = {"model": {}, "effort": {}}
    cohorts, cohort_arms, cohort_evidence = {}, {}, {}
    cohort_contrasts = set()

    def redacted_arm(arm):
        if arm is None:
            return None
        public = {key: arm[key] for key in ("phase", "harness", "model", "effort",
                                             "quality", "metrics", *AGGREGATE_ENUMS)}
        public["missing_provenance"] = sorted(key for key, value in arm["provenance"].items()
                                              if value is None)
        for kind, labels in aliases.items():
            if arm[kind] is not None:
                public[kind] = labels.setdefault(arm[kind], f"{kind}-{len(labels) + 1}")
        return public

    for pair in pairs:
        fields = ("pair_id", "before_phase", "after_phase", "before", "after")
        _aggregate_shape(pair, (*fields, "cohort", "exposure") if cohort_mode else fields)
        ident = pair["pair_id"]
        if type(ident) is not str or not _AGGREGATE_LABEL.fullmatch(ident) or ident in seen_pairs:
            raise ManifestError("aggregate pair identity is invalid or repeated")
        seen_pairs.add(ident)
        contrast = (pair["before_phase"], pair["after_phase"])
        transitions, cumulative = AGGREGATE_TRANSITIONS, AGGREGATE_CUMULATIVE
        cohort = pair["cohort"] if cohort_mode else None
        if cohort_mode:
            _aggregate_cohort(cohort)
            record = cohorts.setdefault(cohort["id"], (len(cohorts) + 1, cohort["baseline"]))
            if record[1] != cohort["baseline"]:
                raise ManifestError("conflicting aggregate cohort baseline")
            if cohort["baseline"] == "recreated":
                transitions, cumulative = AGGREGATE_RECREATED_TRANSITIONS, AGGREGATE_RECREATED_CUMULATIVE
        if contrast not in (*transitions, *cumulative):
            raise ManifestError("aggregate phases are not a declared comparison")
        if cohort_mode:
            contrast_key = (cohort["id"], *contrast)
            if contrast_key in cohort_contrasts:
                raise ManifestError("duplicate aggregate cohort contrast")
            cohort_contrasts.add(contrast_key)
        a, b = pair["before"], pair["after"]
        for arm, phase in ((a, pair["before_phase"]), (b, pair["after_phase"])):
            _aggregate_arm(arm, phase, cohort=cohort)
            if cohort_mode:
                _remember_cohort_arm(cohort, phase, arm, cohort_arms, cohort_evidence)
            if arm is not None:
                for key, identities in seen_identities.items():
                    ident = arm["provenance"][key]
                    if ident is not None:
                        if ident in identities and identities[ident] != arm:
                            raise ManifestError("conflicting aggregate run, launch or session identity")
                        identities[ident] = arm  # Exact arm can be the reference for the next pair.
        status = _aggregate_pair_status(a, b, pair["after_phase"])
        if cohort_mode:
            exposure_status, public_exposure = "not_required", None
            attribution = "endpoint_only" if contrast in cumulative or contrast == ("A", "B") else "unattributed"
            if contrast not in cumulative and pair["after_phase"] in AGGREGATE_EXPOSURE_ROUTES:
                exposure_status, public_exposure = _aggregate_stage_exposure(pair["exposure"], pair["after_phase"], a, b)
                if status in ("synthetic_comparable", "supplied_comparable"):
                    if exposure_status == "verified":
                        attribution = "caller_declared_verified_exposure"
                    else:
                        status = exposure_status
            elif pair["exposure"] is not None:
                raise ManifestError("aggregate exposure applies only to adjacent C stages")
        deltas, delta_percent = {}, {}
        for key in AGGREGATE_METRICS:
            left = a["metrics"][key]["value"] if a is not None else None
            right = b["metrics"][key]["value"] if b is not None else None
            comparable = status in ("synthetic_comparable", "supplied_comparable")
            if key == "cache_write_provider_tokens" and a is not None and b is not None:
                comparable = comparable and a["provider_write_basis"] == b["provider_write_basis"]
            deltas[key] = right - left if comparable and left is not None and right is not None else None
            delta_percent[key] = (round(100 * deltas[key] / left, 6)
                                  if deltas[key] is not None and left > 0 else None)
        result.append({"pair_index": len(result) + 1,
                       "comparison": "cumulative" if contrast in cumulative else "stage",
                       "before_phase": pair["before_phase"], "after_phase": pair["after_phase"],
                       "before": redacted_arm(a), "after": redacted_arm(b),
                       "status": status, "deltas": deltas, "delta_percent": delta_percent})
        if cohort_mode:
            result[-1].update(cohort_index=record[0], baseline=record[1], attribution=attribution,
                              exposure_status=exposure_status, exposure=public_exposure)
    return {"schema": schema, "evidence": "caller_supplied_only", "pairs": result}


def render_aggregate_report(result):
    lines = ["Supplied anonymous aggregates only; no transcript, model or billed-usage verification."]
    for pair in result["pairs"]:
        a, b = pair["before"], pair["after"]
        arm = a or b or {}
        cohort = f" cohort {pair['cohort_index']} {pair['baseline']}" if "cohort_index" in pair else ""
        lines.append(f"pair {pair['pair_index']}{cohort} {arm.get('harness', '-')} {arm.get('model') or '-'} "
                     f"{pair['before_phase']} -> {pair['after_phase']} ({pair['comparison']}): {pair['status']}")
        if "attribution" in pair:
            lines.append(f"  attribution {pair['attribution']}; exposure {pair['exposure_status']}")
        for key in AGGREGATE_METRICS:
            def shown(value):
                if value is None:
                    return "not_measured"
                metric = value["metrics"][key]
                return str(metric["value"]) if metric["value"] is not None else metric["reason"]
            delta = pair["deltas"][key]
            percent = pair["delta_percent"][key]
            suffix = f" ({percent:+g}%)" if percent is not None else ""
            lines.append(f"  {key}: {shown(a)} -> {shown(b)}; delta {delta if delta is not None else '-'}{suffix}")
        for arm in (a, b):
            if arm is not None:
                q = arm["quality"]
                lines.append(f"  {arm['phase']} quality {q['tests_passed']}/{q['tests_total']}, "
                             f"missing/extra {q['missing_changes']}/{q['extra_changes']}, "
                             f"unknown HOLD {q['unknown_hold']}, confirmed {q['oracle_confirmed']}; "
                             f"{arm['origin']}, {arm['source_status']}, {arm['scope']}, {arm['cache_stratum']}; "
                             f"request/input/output basis {arm['request_basis']}/{arm['input_basis']}/{arm['output_basis']}; "
                             f"provider-write basis {arm['provider_write_basis']}")
    return "\n".join(lines)


AGGREGATE_EVIDENCE_SCHEMA = "agent_run_aggregate_evidence_v1"
AGGREGATE_EVIDENCE_COHORT_SCHEMA = "agent_run_aggregate_evidence_v2"


def prepare_aggregate_manifest(result, evidence, *, result_sha256):
    """Project a supplied analyzer result and explicit evidence; never read its paths."""
    _aggregate_shape(result, ("schema_version", "runs", "groups", "pairs"))
    runs = result["runs"]
    if type(result["schema_version"]) is not int or result["schema_version"] != SCHEMA_VERSION or (
            type(runs) is not list or not 1 <= len(runs) <= MAX_RUNS):
        raise ManifestError("aggregate source is not an analyzer result")
    _aggregate_shape(evidence, ("schema", "result_sha256", "pairs"))
    if evidence["schema"] not in (AGGREGATE_EVIDENCE_SCHEMA, AGGREGATE_EVIDENCE_COHORT_SCHEMA):
        raise ManifestError("aggregate evidence schema is invalid")
    cohort_mode = evidence["schema"] == AGGREGATE_EVIDENCE_COHORT_SCHEMA
    if type(result_sha256) is not str or not _AGGREGATE_DIGEST.fullmatch(result_sha256) or (
            evidence["result_sha256"] != result_sha256):
        raise ManifestError("aggregate evidence does not match the supplied result")
    if type(evidence["pairs"]) is not list or not 1 <= len(evidence["pairs"]) <= MAX_RUNS:
        raise ManifestError("aggregate evidence pair count is invalid")
    aliases = {"model": {}, "effort": {}}
    identities = {"run_id": {}, "session_id": {}}
    used = {}
    cohort_sources = {}

    def count(metric):
        if not isinstance(metric, dict):
            return null("missing") if metric is None else null("invalid")
        if not {"value", "reason"} <= metric.keys():
            return null("invalid")
        projected = {key: metric.get(key) for key in ("value", "reason")}
        try:
            _aggregate_count(projected)
        except ManifestError:
            return null("invalid")
        return projected

    def project(spec, phase, *, cohort=None):
        if spec is None:
            return None
        fields = ("run_index", "expected_condition", "origin", "source_status",
                  "surface", "cache_stratum", "provenance", "unknown_hold", "oracle_confirmed")
        _aggregate_shape(spec, fields if cohort is None else (*fields, "cohort"))
        if cohort is not None:
            _aggregate_cohort(spec["cohort"])
            if spec["cohort"] != cohort or spec["expected_condition"] != phase:
                raise ManifestError("aggregate source cohort or phase does not match")
        index = spec["run_index"]
        if not _int(index) or index >= len(runs) or not isinstance(runs[index], dict):
            raise ManifestError("aggregate source run index is invalid")
        run = runs[index]
        if (type(spec["expected_condition"]) is not str or not spec["expected_condition"]
                or len(spec["expected_condition"]) > 4096 or run.get("condition") != spec["expected_condition"]):
            raise ManifestError("aggregate source condition does not match")
        if index in used:
            old_spec, old_arm = used[index]
            if old_spec != spec or old_arm["phase"] != phase:
                raise ManifestError("conflicting aggregate source run evidence")
            return old_arm
        if type(run.get("task_id")) is not str or not run["task_id"]:
            raise ManifestError("aggregate source task is invalid")
        if cohort is not None:
            source_group = (run["task_id"], run.get("execution_mode"))
            if cohort_sources.setdefault(cohort["id"], source_group) != source_group:
                raise ManifestError("aggregate source cohort task or execution mode does not match")
        harness = run.get("harness")
        if harness not in HARNESSES:
            raise ManifestError("aggregate source harness is invalid")
        for key, values in identities.items():
            value = run.get(key)
            if type(value) is not str or not value or value in values:
                raise ManifestError("aggregate source run or session is invalid or reused")
            values[value] = index
        labels = {}
        for key, values in aliases.items():
            value = run.get(key)
            if value is not None and (type(value) is not str or not value):
                raise ManifestError("aggregate source model or effort is invalid")
            labels[key] = None if value is None else values.setdefault(value, f"{key}-{len(values) + 1}")
        scope = _mapping(run.get("scope")).get("total")
        scope = scope if scope in ("parent_only", "including_subagents") else "unknown"
        node = _mapping(run.get("total_including_subagents"))
        tokens = _mapping(node.get("tokens"))
        transcript = _mapping(run.get("transcript"))
        timing = _mapping(run.get("timing"))
        source_status = spec["source_status"]
        if source_status not in AGGREGATE_ENUMS["source_status"]:
            raise ManifestError("aggregate source status is invalid")
        if (run.get("errors") != [] or run.get("warnings") != [] or run.get("concurrent") is not False
                or type(run.get("execution_mode")) is not str or not run["execution_mode"]
                or _mapping(run.get("binding")).get("status") != "bound"
                or type(transcript.get("bad_lines")) is not int or transcript["bad_lines"] != 0
                or scope == "unknown" or not node
                or _mapping(run.get("window")).get("end_rule") not in
                ("first_inbound_input_after_report_sent_at", "whole_transcript:no_inbound_input_after_report")
                or timing.get("work_end_source") != "report_sent_at"):
            source_status = "incomplete"
        start = transcript.get("first_request_source")
        if start not in AGGREGATE_ENUMS["start_source"] or start != timing.get("work_start_source"):
            start = "unknown"
        outcome = _mapping(run.get("outcome"))
        arm = dict(phase=phase, harness=harness, **labels, origin=spec["origin"],
                   source_status=source_status, surface=spec["surface"], scope=scope,
                   cache_stratum=spec["cache_stratum"],
                   request_basis={"claude-code": "claude_request_ids", "codex": "codex_usage_advances",
                                  "agy": "agy_planner_steps"}[harness],
                   provider_write_basis="unknown", input_basis="includes_cache",
                   output_basis="raw_provider" if harness == "agy" else "includes_reasoning",
                   start_source=start, provenance=spec["provenance"],
                   quality={**{key: outcome.get(key) for key in OUTCOME_INTS},
                            "unknown_hold": spec["unknown_hold"], "oracle_confirmed": spec["oracle_confirmed"]},
                   metrics=dict(request_observations=count(node.get("model_requests")),
                                physical_requests={"value": None, "reason": "unverified"},
                                input_tokens=count(tokens.get("cumulative_input")),
                                cache_read_tokens=count(tokens.get("cache_read")),
                                cache_write_recorded_tokens=count(tokens.get("cache_write")),
                                cache_write_provider_tokens={"value": None, "reason": "unverified"},
                                output_tokens=count(tokens.get("output_incl_reasoning"))))
        if cohort is not None:
            arm["cohort"] = cohort
        _aggregate_arm(arm, phase, cohort=cohort)
        used[index] = (spec, arm)
        return arm

    pairs = []
    for item in evidence["pairs"]:
        fields = ("before_phase", "after_phase", "before", "after")
        _aggregate_shape(item, (*fields, "cohort", "exposure") if cohort_mode else fields)
        a, b = item["before_phase"], item["after_phase"]
        cohort = item["cohort"] if cohort_mode else None
        transitions, cumulative = AGGREGATE_TRANSITIONS, AGGREGATE_CUMULATIVE
        if cohort_mode:
            _aggregate_cohort(cohort)
            if cohort["baseline"] == "recreated":
                transitions, cumulative = AGGREGATE_RECREATED_TRANSITIONS, AGGREGATE_RECREATED_CUMULATIVE
        if (a, b) not in (*transitions, *cumulative):
            raise ManifestError("aggregate source phases are not a declared comparison")
        before, after = project(item["before"], a, cohort=cohort), project(item["after"], b, cohort=cohort)
        if before is not None and after is not None:
            ra, rb = (runs[item[key]["run_index"]] for key in ("before", "after"))
            if (ra["task_id"] != rb["task_id"] or ra.get("execution_mode") != rb.get("execution_mode")):
                raise ManifestError("aggregate source task or execution mode does not match")
        pairs.append(dict(pair_id=f"pair-{len(pairs) + 1}", before_phase=a, after_phase=b,
                          before=before, after=after))
        if cohort_mode:
            pairs[-1]["cohort"] = cohort
            pairs[-1]["exposure"] = item["exposure"]
    manifest = {"schema": AGGREGATE_COHORT_SCHEMA if cohort_mode else AGGREGATE_SCHEMA, "pairs": pairs}
    analyze_aggregate_report(manifest)  # Also check declared cross-pair identities.
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("manifest")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--aggregate-report", action="store_true", help="report supplied anonymous pairs without opening transcripts")
    modes.add_argument("--prepare-aggregate", action="store_true", help="project a supplied analyzer result and evidence into an aggregate manifest")
    parser.add_argument("--evidence-sidecar", help="explicit evidence JSON, required for --prepare-aggregate")
    parser.add_argument("--json", action="store_true", help="print the full JSON result instead of the table")
    parser.add_argument("--out", help="also write the JSON result here (the only file this tool writes)")
    parser.add_argument("--max-bytes", type=int, default=MAX_BYTES, help="read cap per transcript")
    parser.add_argument("--execution-mode", help="only analyze runs with this execution_mode")
    parser.add_argument("--home", help="home directory that holds .gemini (default: $HOME)")
    args = parser.parse_args(argv)
    if args.max_bytes <= 0:
        parser.error("--max-bytes must be positive")
    if args.prepare_aggregate != (args.evidence_sidecar is not None):
        parser.error("--prepare-aggregate requires --evidence-sidecar, which is not used in other modes")
    try:
        if args.prepare_aggregate:
            if args.home is not None or args.execution_mode is not None or args.max_bytes != MAX_BYTES:
                parser.error("transcript options do not apply to --prepare-aggregate")
            source, digest = load_manifest(args.manifest, strict=True, fingerprint=True)
            result = prepare_aggregate_manifest(source, load_manifest(args.evidence_sidecar, strict=True),
                                                result_sha256=digest)
        elif args.aggregate_report:
            if args.home is not None or args.execution_mode is not None or args.max_bytes != MAX_BYTES:
                parser.error("transcript options do not apply to --aggregate-report")
            result = analyze_aggregate_report(load_manifest(args.manifest, strict=True))
        else:
            result = analyze_manifest(load_manifest(args.manifest), home=args.home, max_bytes=args.max_bytes,
                                      execution_mode=args.execution_mode)
    except ManifestError as error:
        print(f"agent_runs: {error}", file=sys.stderr)
        return 2
    if args.out:
        try:
            write_json(args.out, result)
        except OSError as error:
            print(f"agent_runs: cannot write --out: {error.strerror}", file=sys.stderr)
            return 2
    if args.json or args.prepare_aggregate:
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print(render_aggregate_report(result) if args.aggregate_report else render_table(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
