"""bench/agent_runs.py: synthetic transcripts only; nothing here reads a real log."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_runs", ROOT / "bench/agent_runs.py")
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)

SID = "11111111-2222-3333-4444-555555555555"
T0 = "2026-12-07T06:00:00+00:00"


def ts(seconds):
    return f"2026-12-07T06:{seconds // 60:02d}:{seconds % 60:02d}Z"


def write(path, records, tail=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = b"".join((r if isinstance(r, bytes) else json.dumps(r).encode()) + b"\n" for r in records)
    path.write_bytes(body + tail)
    return str(path)


def usage(i, cr, cw, o):
    return {"input_tokens": i, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw, "output_tokens": o}


def assistant(sec, rid, use=None, blocks=(), sid=SID, **extra):
    message = {"model": "m", "content": list(blocks)}
    if use is not None:
        message["usage"] = use
    return {"type": "assistant", "sessionId": sid, "timestamp": ts(sec), "requestId": rid, "message": message, **extra}


def tool_use(name, ident):
    return {"type": "tool_use", "id": ident, "name": name, "input": {"secret": "never stored"}}


def claude_records():
    return [
        {"type": "user", "sessionId": SID, "timestamp": ts(5), "message": {"content": "hi"}},
        {"type": "api-request", "sessionId": SID, "timestamp": ts(6)},
        # one request, three records, usage repeated (and output still growing)
        assistant(8, "req_1", usage(2, 100, 50, 10), [{"type": "thinking"}]),
        assistant(9, "req_1", usage(2, 100, 50, 30), [tool_use("Bash", "t1")]),
        assistant(9, "req_1", usage(2, 100, 50, 30), [tool_use("Read", "t2")]),
        {"type": "user", "sessionId": SID, "timestamp": ts(10), "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": True},
            {"type": "tool_result", "tool_use_id": "t2"}]}},
        assistant(20, "req_2", usage(3, 200, 0, 40), [tool_use("Edit", "t3")]),
        # sidechain work is excluded entirely
        assistant(25, "req_side", usage(999, 999, 999, 999), [tool_use("Bash", "t9")], isSidechain=True),
        # a synthetic API-error record is not a request
        assistant(26, "req_err", usage(0, 0, 0, 0), [], isApiErrorMessage=True, error="rate_limit")
        | {"message": {"model": "<synthetic>", "content": []}},
    ]


def claude_run(tmp_path, records=None, sid=SID, **over):
    path = write(tmp_path / "proj" / f"{sid}.jsonl", records if records is not None else claude_records())
    run = {"run_id": "r1", "task_id": "t", "condition": "A", "harness": "claude-code", "model": "m",
           "session_id": sid, "transcript_path": path, "spawn_requested_at": "2026-12-07T06:00:00Z",
           "report_sent_at": "2026-12-07T06:00:30Z", "execution_mode": "seq_AB"}
    run.update(over)
    return run


def analyze(runs, tmp_path, **kwargs):
    return ar.analyze_manifest({"schema_version": 1, "runs": runs}, home=str(tmp_path / "home"), **kwargs)


def one(runs, tmp_path, **kwargs):
    return analyze(runs if isinstance(runs, list) else [runs], tmp_path, **kwargs)["runs"][0]


def val(run, name):
    node = run["metrics"]
    for part in name.split("."):
        node = node[part]
    return node["value"], node["reason"]


def test_claude_dedupes_request_ids_and_excludes_sidechain(tmp_path):
    run = one(claude_run(tmp_path), tmp_path)
    assert run["binding"]["status"] == "bound"
    assert val(run, "model_requests") == (2, None)
    assert val(run, "tokens.output") == (30 + 40, None)  # per-request max, never summed duplicates
    assert val(run, "tokens.uncached_input") == (5, None)
    assert val(run, "tokens.cache_read") == (300, None)
    assert val(run, "tokens.cache_write") == (50, None)
    assert val(run, "tokens.cumulative_input") == (152 + 203, None)
    assert val(run, "tokens.max_context") == (203, None)
    assert val(run, "tool_calls_by_name") == ({"Bash": 1, "Edit": 1, "Read": 1}, None)
    assert val(run, "tool_calls_total") == (3, None)
    assert val(run, "tool_errors") == (1, None)
    assert val(run, "api_error_count") == (1, None)
    assert val(run, "api_errors_by_type") == ({"rate_limit": 1}, None)
    assert val(run, "api_retry_count") == (None, "unsupported")
    assert val(run, "test_reruns") == (None, "unsupported")
    assert val(run, "startup_seconds") == (6.0, None)
    assert val(run, "work_seconds") == (24.0, None)  # report_sent_at 30 - first request 6
    assert run["timing"]["work_end_source"] == "report_sent_at"
    assert "never stored" not in json.dumps(run)


def test_mail_wait_is_excluded_and_merged(tmp_path):
    waits = [{"start": ts(10), "end": ts(14)}, {"start": ts(12), "end": ts(16)},
             {"start": ts(0), "end": ts(7)}]  # overlap merged, leading span clipped to work window
    run = one(claude_run(tmp_path, mail_wait=waits), tmp_path)
    assert val(run, "mail_wait_seconds") == (7.0, None)  # 10-16 plus 6-7
    assert val(run, "work_seconds") == (17.0, None)


def test_claude_missing_usage_is_null_not_zero(tmp_path):
    records = [assistant(8, "req_1", {"output_tokens": 5}, [])]
    run = one(claude_run(tmp_path, records, report_sent_at=None), tmp_path)
    assert val(run, "model_requests") == (1, None)
    assert val(run, "tokens.output") == (5, None)
    assert val(run, "tokens.cache_read") == (None, "missing")
    assert val(run, "tokens.max_context") == (None, "missing")
    assert val(run, "startup_seconds") == (8.0, None)  # no api-request record: first assistant record
    assert run["transcript"]["first_request_source"] == "first_assistant_record"
    records = [assistant(8, "req_1", None, [])]
    run = one(claude_run(tmp_path, records), tmp_path)
    assert val(run, "tokens.output") == (None, "missing")


@pytest.mark.parametrize("field,bad,metric", [
    ("input_tokens", True, "uncached_input"),
    ("cache_read_input_tokens", -1, "cache_read"),
    ("cache_creation_input_tokens", 1.0, "cache_write"),
    ("output_tokens", "10", "output"),
])
@pytest.mark.parametrize("bad_first", [False, True])
def test_claude_malformed_stream_usage_is_not_repaired_by_valid_repeat(field, bad, metric, bad_first):
    good = usage(3, 4, 0, 7)
    pair = [assistant(8, "r1", good), assistant(9, "r1", {field: bad})]
    if bad_first:
        pair = [assistant(8, "r1", {field: bad}), assistant(9, "r1", good)]
    records = pair + [assistant(10, "r2", usage(1, 2, 0, 3))]

    class FixtureReader:
        def records(self):
            return iter(records)

    collected = ar.collect_claude(FixtureReader(), SID, SID + ".jsonl")
    collected["harness"] = "claude-code"
    result = ar._scope_metrics(collected)
    assert result["model_requests"] == ar.ok(2)
    expected = {"uncached_input": 4, "cache_read": 6, "cache_write": 0, "output": 10}
    for name, value in expected.items():
        assert result["tokens"][name] == (ar.null("invalid") if name == metric else ar.ok(value))
    assert result["tokens"]["cumulative_input"] == (
        ar.ok(10) if metric == "output" else ar.null("invalid"))
    assert collected["warnings"] == []
    merged = ar._scope_metrics(ar._merge([collected], "claude-code"))
    assert merged["tokens"] == result["tokens"]


@pytest.mark.parametrize("bad,all_fields", [
    ([], True),
    (False, True),
    ({"output_tokens_details": "malformed"}, False),
    ({"output_tokens_details": {"thinking_tokens": True}}, False),
])
def test_claude_malformed_usage_container_and_reasoning_are_not_numeric(bad, all_fields):
    records = [assistant(8, "r1", bad),
               assistant(9, "r1", dict(usage(3, 4, 0, 7), output_tokens_details={"thinking_tokens": 2}))]

    class FixtureReader:
        def records(self):
            return iter(records)

    collected = ar.collect_claude(FixtureReader(), SID, SID + ".jsonl")
    collected["harness"] = "claude-code"
    result = ar._scope_metrics(collected)
    assert result["model_requests"] == ar.ok(1)
    assert result["tokens"]["reasoning"] == ar.null("invalid")
    assert result["tokens"]["output"] == (ar.null("invalid") if all_fields else ar.ok(7))
    assert result["tokens"]["cumulative_input"] == (ar.null("invalid") if all_fields else ar.ok(7))
    assert collected["warnings"] == []


def test_claude_omitted_stream_fields_allow_explicit_zero_and_valid_maximum():
    records = [assistant(8, "r1", None),
               assistant(9, "r1", usage(0, 0, 0, 1)),
               assistant(10, "r1", {"cache_read_input_tokens": None, "output_tokens": 3})]

    class FixtureReader:
        def records(self):
            return iter(records)

    collected = ar.collect_claude(FixtureReader(), SID, SID + ".jsonl")
    collected["harness"] = "claude-code"
    result = ar._scope_metrics(collected)
    assert result["model_requests"] == ar.ok(1)
    assert collected["warnings"] == []
    for name in ("uncached_input", "cache_read", "cache_write", "cumulative_input"):
        assert result["tokens"][name] == ar.ok(0)
    assert result["tokens"]["output"] == ar.ok(3)


def test_claude_assistant_without_request_id_is_ambiguous(tmp_path):
    record = assistant(8, "x", usage(1, 1, 1, 1))
    del record["requestId"]
    run = one(claude_run(tmp_path, [record]), tmp_path)
    assert val(run, "model_requests") == (None, "ambiguous")
    assert val(run, "tokens.output") == (None, "ambiguous")


@pytest.mark.parametrize("case", ["user-only", "api-start-only", "synthetic-error-only", "after-window"])
def test_claude_unobserved_requests_are_missing_not_zero(tmp_path, case):
    user = {"type": "user", "sessionId": SID, "timestamp": ts(3), "message": {"content": "hi"}}
    api = {"type": "api-request", "sessionId": SID, "timestamp": ts(4)}
    records = [user] if case == "user-only" else [api]
    options = {}
    if case == "synthetic-error-only":
        records.append(assistant(5, "ignored", isApiErrorMessage=True, error="rate_limit")
                       | {"message": {"model": "<synthetic>"}})
    elif case == "after-window":
        options["report_sent_at"] = ts(6)
        records += [dict(user, timestamp=ts(7)), assistant(8, "late", usage(1, 0, 0, 2))]
    run = one(claude_run(tmp_path, records, **options), tmp_path)
    assert run["binding"]["status"] == "bound"
    assert "claude_request_observation_missing" in run["warnings"]
    for scope in (run["metrics"], run["total_including_subagents"]):
        assert scope["model_requests"] == ar.null("missing")
        assert all(value == ar.null("missing") for value in scope["tokens"].values())
        assert scope["tool_calls_total"] == ar.ok(0)
        assert scope["api_error_count"] == ar.ok(1 if case == "synthetic-error-only" else 0)
    if case == "after-window":
        assert run["window"] == {"end_rule": "first_inbound_input_after_report_sent_at",
                                 "records_excluded_after_window": 2}


@pytest.mark.parametrize("use", [None, usage(0, 0, 0, 0)])
def test_claude_observed_request_identity_is_not_missing_because_of_usage(tmp_path, use):
    run = one(claude_run(tmp_path, [assistant(8, "observed", use)]), tmp_path)
    assert run["warnings"] == []
    for scope in (run["metrics"], run["total_including_subagents"]):
        assert scope["model_requests"] == ar.ok(1)
        expected = ar.null("missing") if use is None else ar.ok(0)
        for key in ("cumulative_input", "cache_read", "cache_write", "output"):
            assert scope["tokens"][key] == expected


def test_claude_empty_file_is_unbound_not_a_zero_observation(tmp_path):
    run = one(claude_run(tmp_path, []), tmp_path)
    assert run["binding"]["status"] == "unbound"
    assert val(run, "model_requests") == (None, "unbound")


def test_claude_unobserved_sidechain_cannot_certify_complete_totals():
    class FixtureReader:
        def __init__(self, records):
            self.rows = records

        def records(self):
            return iter(self.rows)

    parent = ar.collect_claude(FixtureReader([assistant(8, "parent", usage(1, 0, 0, 2))]),
                               SID, SID + ".jsonl")
    child = ar.collect_claude(FixtureReader([{"type": "api-request", "sessionId": SID,
                                              "timestamp": ts(9)}]),
                              SID, "agent-fixture.jsonl", sub=True)
    parent["harness"] = child["harness"] = "claude-code"
    assert child["bound"] is True
    assert ar._scope_metrics(parent)["model_requests"] == ar.ok(1)
    assert "claude_request_observation_missing" in child["warnings"]
    merged = ar._scope_metrics(ar._merge([parent, child], "claude-code"))
    assert merged["model_requests"] == ar.null("missing")
    assert all(value == ar.null("missing") for value in merged["tokens"].values())


def test_claude_other_session_is_refused(tmp_path):
    other = "99999999-2222-3333-4444-555555555555"
    # filename says the stated session, content says another one
    run = one(claude_run(tmp_path, [assistant(8, "r", usage(1, 1, 1, 1), sid=other)]), tmp_path)
    assert run["binding"]["status"] == "unbound"
    assert val(run, "model_requests") == (None, "unbound")
    assert val(run, "tokens.output") == (None, "unbound")
    # filename of another session
    good = claude_run(tmp_path)
    renamed = tmp_path / "proj" / f"{other}.jsonl"
    Path(good["transcript_path"]).rename(renamed)
    run = one(dict(good, transcript_path=str(renamed)), tmp_path)
    assert run["binding"]["status"] == "unbound"
    assert val(run, "tool_calls_total") == (None, "unbound")


def test_missing_transcript_and_non_regular_file(tmp_path):
    run = one(claude_run(tmp_path, transcript_path=str(tmp_path / "nope" / f"{SID}.jsonl")), tmp_path)
    assert run["binding"]["status"] == "missing"
    assert val(run, "model_requests") == (None, "missing")
    directory = tmp_path / "d" / f"{SID}.jsonl"
    directory.mkdir(parents=True)
    assert one(claude_run(tmp_path, transcript_path=str(directory)), tmp_path)["binding"]["status"] == "missing"


def test_symlink_transcript_is_refused(tmp_path):
    real = Path(claude_run(tmp_path)["transcript_path"])
    link = tmp_path / "link" / real.name
    link.parent.mkdir()
    link.symlink_to(real)
    run = one(claude_run(tmp_path, transcript_path=str(link)), tmp_path)
    assert run["binding"]["status"] == "missing"


def test_broken_json_lines_are_counted_and_skipped(tmp_path):
    records = claude_records()
    records.insert(3, b"{not json")
    run = one(claude_run(tmp_path, records), tmp_path)
    assert run["transcript"]["bad_lines"] == 1
    assert val(run, "model_requests") == (2, None)
    assert "bad_json_lines:1" in run["warnings"]


def test_truncated_final_line_marks_metrics_truncated(tmp_path):
    run = claude_run(tmp_path)
    write(Path(run["transcript_path"]), claude_records(), tail=b'{"type":"assistant","sess')
    run = one(run, tmp_path)
    assert run["binding"]["status"] == "bound"
    assert val(run, "model_requests") == (None, "truncated")
    assert val(run, "tokens.output") == (None, "truncated")


def test_size_cap_reports_truncated_not_partial_numbers(tmp_path):
    run = one(claude_run(tmp_path), tmp_path, max_bytes=300)
    assert val(run, "model_requests") == (None, "truncated")
    assert run["transcript"]["bytes_read"] <= 300


def test_oversize_line_is_skipped_not_read_unbounded(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "MAX_LINE", 1000)
    records = claude_records()
    records.insert(2, b'{"pad":"' + b"x" * 3000 + b'"}')
    run = one(claude_run(tmp_path, records), tmp_path)
    assert run["transcript"]["bad_lines"] >= 1


def codex_token(sec, total, last, info=True):
    payload = {"type": "token_count", "info": None}
    if info:
        payload["info"] = {"total_token_usage": total, "last_token_usage": last}
    return {"type": "event_msg", "timestamp": ts(sec), "payload": payload}


def usage_codex(i, c, o, w=0):
    return {"input_tokens": i, "cached_input_tokens": c, "cache_write_input_tokens": w, "output_tokens": o,
            "total_tokens": i + o}


def codex_run(tmp_path, records=None, sid=SID, first=None, **over):
    meta = first or {"type": "session_meta", "timestamp": ts(1), "payload": {"id": sid}}
    body = records if records is not None else [
        {"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_started"}},
        {"type": "response_item", "timestamp": ts(5), "payload": {"type": "custom_tool_call", "name": "exec",
                                                                 "call_id": "c1", "input": "SECRET"}},
        {"type": "response_item", "timestamp": ts(5), "payload": {"type": "custom_tool_call", "name": "exec",
                                                                 "call_id": "c1", "input": "SECRET"}},
        {"type": "response_item", "timestamp": ts(6), "payload": {"type": "function_call", "name": "apply_patch",
                                                                 "call_id": "c2"}},
        codex_token(7, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50)),
        codex_token(8, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50)),  # repeated: not a request
        codex_token(9, usage_codex(1000, 400, 50), None, info=False),  # quota-only (null info)
        codex_token(15, usage_codex(2500, 1300, 120), usage_codex(1500, 900, 70)),
        codex_token(16, usage_codex(2500, 1300, 120), usage_codex(1500, 900, 70)),
        codex_token(17, {"output_tokens": 1}, {}),  # regressed / partial cumulative: ignored
    ]
    path = write(tmp_path / "rollout" / f"rollout-{sid}.jsonl", [meta] + body)
    run = {"run_id": "c", "task_id": "t", "condition": "A", "harness": "codex", "model": "m", "session_id": sid,
           "transcript_path": path, "spawn_requested_at": "2026-12-07T06:00:00Z"}
    run.update(over)
    return run


def test_codex_cumulative_repeated_and_quota_only_events(tmp_path):
    run = one(codex_run(tmp_path), tmp_path)
    assert val(run, "model_requests") == (2, None)
    assert val(run, "tokens.output") == (120, None)
    assert val(run, "tokens.cache_read") == (1300, None)
    assert val(run, "tokens.uncached_input") == (600 + 600, None)  # input minus cached subset
    assert val(run, "tokens.cumulative_input") == (2500, None)
    assert val(run, "tokens.max_context") == (1500, None)
    assert val(run, "tokens.cache_write") == (0, None)
    assert val(run, "tool_calls_by_name") == ({"apply_patch": 1}, None)  # the exec cell has no nested call
    assert val(run, "tool_cells") == (1, None)  # call_id dedupe
    assert val(run, "tool_errors") == (None, "unsupported")
    assert val(run, "api_error_count") == (None, "unsupported")
    assert val(run, "startup_seconds") == (4.0, None)  # spawn -> task_started
    assert val(run, "work_seconds") == (11.0, None)  # task_started -> last advancing token_count
    assert "SECRET" not in json.dumps(run)


def test_codex_derives_request_from_cumulative_when_last_usage_missing(tmp_path):
    body = [codex_token(7, usage_codex(1000, 400, 50), {}), codex_token(9, usage_codex(2200, 1000, 90), {})]
    run = one(codex_run(tmp_path, body), tmp_path)
    assert val(run, "tokens.output") == (90, None)
    assert val(run, "tokens.max_context") == (1200, None)


@pytest.mark.parametrize("case", ["meta-only", "task-without-usage", "quota-only", "after-window"])
def test_codex_unobserved_requests_are_missing_not_zero(tmp_path, case):
    task = {"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_started"}}
    tool = {"type": "response_item", "timestamp": ts(5), "payload": {
        "type": "function_call", "name": "apply_patch", "call_id": "fixture-call"}}
    records = [] if case == "meta-only" else [task, tool]
    options = {}
    if case == "quota-only":
        records += [codex_token(7, {}, {}, info=False), codex_token(8, {}, {})]
    elif case == "after-window":
        options["report_sent_at"] = ts(6)
        records += [{"type": "event_msg", "timestamp": ts(7), "payload": {"type": "user_message"}},
                    codex_token(8, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50))]
    run = one(codex_run(tmp_path, records=records, **options), tmp_path)
    assert run["binding"]["status"] == "bound"
    assert "codex_usage_missing" in run["warnings"]
    assert run["scope"]["total"] == "parent_only"
    for scope in (run["metrics"], run["total_including_subagents"]):
        assert scope["model_requests"] == ar.null("missing")
        assert all(value == ar.null("missing") for value in scope["tokens"].values())
        assert scope["tool_calls_total"] == ar.ok(0 if case == "meta-only" else 1)
    if case == "after-window":
        assert run["window"] == {"end_rule": "first_inbound_input_after_report_sent_at",
                                 "records_excluded_after_window": 2}


def test_codex_other_session_refused(tmp_path):
    other = {"type": "session_meta", "payload": {"id": "99999999-2222-3333-4444-555555555555"}}
    assert one(codex_run(tmp_path, first=other), tmp_path)["binding"]["status"] == "unbound"
    notmeta = {"type": "event_msg", "payload": {"id": SID}}
    run = one(codex_run(tmp_path, first=notmeta), tmp_path)
    assert val(run, "model_requests") == (None, "unbound")


def agy_step(index, kind="PLANNER_RESPONSE", sec=0, usage_=(10, 100), out=5, tools=(), status="DONE", source="MODEL"):
    step = {"step_index": index, "type": kind, "source": source, "status": status, "created_at": ts(sec),
            "content": "TEXT"}
    if usage_ is not None:
        step.update(input_tokens=usage_[0], cache_read_tokens=usage_[1], output_tokens=out, model="agy-model")
    if tools:
        step["tool_calls"] = [{"name": n, "args": {"x": "SECRET"}} for n in tools]
    return step


def agy_run(tmp_path, steps, sid=SID, name="transcript_full.jsonl", **over):
    path = write(tmp_path / "home" / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs" / name, steps)
    run = {"run_id": "a", "task_id": "t", "condition": "A", "harness": "agy", "model": "m", "session_id": sid,
           "transcript_path": path, "spawn_requested_at": "2026-12-07T06:00:00Z"}
    run.update(over)
    return run


def test_agy_steps_with_usage(tmp_path):
    steps = [agy_step(0, "USER_INPUT", 3, None, source="USER_EXPLICIT"),
             agy_step(2, sec=10, usage_=(100, 0), out=20, tools=["read_file", "run_command"]),
             agy_step(3, "GENERIC", 11, None, status="ERROR"),
             agy_step(9, sec=20, usage_=(30, 100), out=10, tools=["run_command"]),
             agy_step(9, sec=21, usage_=(30, 100), out=10, tools=["run_command"])]  # same step repeated
    run = one(agy_run(tmp_path, steps), tmp_path)
    assert run["binding"]["status"] == "bound"
    assert val(run, "model_requests") == (2, None)
    assert val(run, "tokens.output") == (30, None)
    assert val(run, "tokens.uncached_input") == (130, None)
    assert val(run, "tokens.cache_read") == (100, None)
    assert val(run, "tokens.cache_write") == (None, "unsupported")
    assert val(run, "tokens.max_context") == (130, None)
    assert val(run, "tool_calls_by_name") == ({"read_file": 1, "run_command": 2}, None)
    assert val(run, "tool_errors") == (1, None)
    assert val(run, "startup_seconds") == (3.0, None)
    assert "SECRET" not in json.dumps(run) and "TEXT" not in json.dumps(run)


def test_agy_step_without_usage_is_null_not_zero(tmp_path):
    steps = [agy_step(2, sec=10, usage_=(100, 0)), agy_step(5, sec=12, usage_=None)]
    run = one(agy_run(tmp_path, steps), tmp_path)
    assert val(run, "model_requests") == (None, "missing")
    assert val(run, "tokens.output") == (None, "missing")
    assert val(run, "tool_calls_total") == (0, None)


@pytest.mark.parametrize("case", ["empty", "input-only", "non-model-planner", "model-error-only", "after-window"])
def test_agy_unobserved_requests_are_missing_not_zero(tmp_path, case):
    user = agy_step(0, "USER_INPUT", 3, None, source="USER_EXPLICIT")
    steps = [] if case == "empty" else [user]
    options = {}
    if case == "non-model-planner":
        steps.append(agy_step(1, sec=4, source="USER_EXPLICIT"))
    elif case == "model-error-only":
        steps.append(agy_step(1, "GENERIC", 4, None, status="ERROR"))
    elif case == "after-window":
        options["report_sent_at"] = ts(6)
        steps += [agy_step(2, "USER_INPUT", 7, None, source="USER_EXPLICIT"),
                  agy_step(3, sec=8)]
    run = one(agy_run(tmp_path, steps, **options), tmp_path)
    assert run["binding"]["status"] == "bound"
    assert "agy_usage_missing" in run["warnings"]
    assert run["scope"]["total"] == "parent_only"
    for scope in (run["metrics"], run["total_including_subagents"]):
        assert scope["model_requests"] == ar.null("missing")
        assert all(value == ar.null("missing") for value in scope["tokens"].values())
        assert scope["tool_calls_total"] == ar.ok(0)
    assert run["metrics"]["tool_errors"] == ar.ok(1 if case == "model-error-only" else 0)
    if case == "after-window":
        assert run["window"] == {"end_rule": "first_inbound_input_after_report_sent_at",
                                 "records_excluded_after_window": 2}


def test_agy_observed_zero_usage_is_a_request(tmp_path):
    run = one(agy_run(tmp_path, [agy_step(0, usage_=(0, 0), out=0)]), tmp_path)
    assert run["warnings"] == []
    for scope in (run["metrics"], run["total_including_subagents"]):
        assert scope["model_requests"] == ar.ok(1)
        assert scope["tokens"]["cumulative_input"] == ar.ok(0)
        assert scope["tokens"]["cache_read"] == ar.ok(0)
        assert scope["tokens"]["output"] == ar.ok(0)


@pytest.mark.parametrize("bad", [True, -1, 1.0, "5", [], {}])
def test_agy_malformed_cache_read_never_becomes_numeric(bad):
    records = [agy_step(2, usage_=(100, 0), out=20),
               agy_step(5, usage_=(30, 5), out=9),
               agy_step(5, usage_=(30, bad), out=10)]

    class FixtureReader:
        def records(self):
            return iter(records)

    collected = ar.collect_agy(FixtureReader(), SID, "transcript_full.jsonl")
    collected["harness"] = "agy"
    result = ar._scope_metrics(collected)
    assert result["model_requests"] == ar.ok(2)
    assert result["tokens"]["uncached_input"] == ar.ok(130)
    assert result["tokens"]["output"] == ar.ok(30)
    for name in ("cache_read", "cumulative_input", "max_context"):
        assert result["tokens"][name] == ar.null("invalid")
    assert result["tokens"]["cache_write"] == ar.null("unsupported")
    assert collected["warnings"] == []


@pytest.mark.parametrize("cache,omit", [(None, False), (None, True), (0, False), (8, False)])
def test_agy_cache_read_uses_the_final_step_and_preserves_missing_or_zero(cache, omit):
    final = agy_step(2, usage_=(100, cache), out=20)
    records = [agy_step(2, usage_=(100, True), out=19), final]
    if omit:
        del final["cache_read_tokens"]

    class FixtureReader:
        def records(self):
            return iter(records)

    collected = ar.collect_agy(FixtureReader(), SID, "transcript_full.jsonl")
    collected["harness"] = "agy"
    result = ar._scope_metrics(collected)
    assert collected["warnings"] == []
    assert result["model_requests"] == ar.ok(1)
    assert result["tokens"]["output"] == ar.ok(20)
    assert result["tokens"]["cache_read"] == (ar.null("missing") if cache is None else ar.ok(cache))
    assert result["tokens"]["cumulative_input"] == (
        ar.null("missing") if cache is None else ar.ok(100 + cache))


def test_agy_path_must_be_the_session_log(tmp_path):
    good = agy_run(tmp_path, [agy_step(2)])
    other = "99999999-2222-3333-4444-555555555555"
    assert one(dict(good, session_id=other), tmp_path)["binding"]["status"] == "unbound"
    stray = write(tmp_path / "elsewhere" / "transcript.jsonl", [agy_step(2)])
    assert one(dict(good, transcript_path=stray), tmp_path)["binding"]["status"] == "unbound"
    assert val(one(dict(good, transcript_path=stray), tmp_path), "model_requests") == (None, "unbound")
    badname = agy_run(tmp_path, [agy_step(2)], name="notes.jsonl")
    assert one(badname, tmp_path)["binding"]["status"] == "unbound"


def test_failed_oracle_run_is_reported_and_still_measured(tmp_path):
    outcome = {"tests_passed": 3, "tests_total": 5, "missing_changes": 1, "extra_changes": 0, "oracle_version": "o1"}
    run = one(claude_run(tmp_path, outcome=outcome), tmp_path)
    assert run["success"] is False
    assert val(run, "model_requests") == (2, None)
    assert one(claude_run(tmp_path), tmp_path)["success"] is None
    good = dict(outcome, tests_passed=5, missing_changes=0)
    assert one(claude_run(tmp_path, outcome=good), tmp_path)["success"] is True


@pytest.mark.parametrize("change,message", [
    ({"harness": "gemini"}, "harness"),
    ({"session_id": None}, "session_id"),
    ({"spawn_requested_at": "2026-12-07T06:00:00"}, "spawn_requested_at"),
    ({"transcript_path": "relative/x.jsonl"}, "absolute"),
    ({"mail_wait": [{"start": T0, "end": "2026-12-07T05:00:00+00:00"}]}, "mail_wait"),
    ({"outcome": {"tests_passed": -1}}, "outcome"),
    ({"concurrent": "yes"}, "concurrent"),
])
def test_manifest_run_validation_errors(tmp_path, change, message):
    run = one(claude_run(tmp_path, **change), tmp_path)
    assert run["binding"]["status"] == "invalid"
    assert any(message in error for error in run["errors"])
    assert val(run, "model_requests") == (None, "invalid")


def test_manifest_structural_errors_and_duplicates(tmp_path):
    for bad in ({}, {"schema_version": 2, "runs": [{}]}, {"schema_version": 1, "runs": []},
                {"schema_version": 1, "runs": "x"}):
        with pytest.raises(ar.ManifestError):
            ar.validate_manifest(bad)
    run = claude_run(tmp_path)
    result = analyze([run, dict(run)], tmp_path)
    assert any("duplicate" in e for e in result["runs"][1]["errors"])
    path = tmp_path / "m.json"
    path.write_text("{broken")
    with pytest.raises(ar.ManifestError):
        ar.load_manifest(str(path))
    assert ar.main([str(path)]) == 2


def test_groups_pool_execution_modes_and_filter(tmp_path):
    runs = []
    for i, mode in enumerate(("seq_AB", "seq_BA", "parallel")):
        runs.append(claude_run(tmp_path, run_id=f"a{i}", condition="A", execution_mode=mode, concurrent=mode == "parallel"))
    runs.append(claude_run(tmp_path, run_id="b0", condition="B", execution_mode="parallel"))
    result = analyze(runs, tmp_path)
    groups = {g["condition"]: g for g in result["groups"]}
    assert groups["A"]["n"] == 3 and groups["A"]["status"] == "ok"  # modes do not split the cell
    assert groups["A"]["execution_modes"] == {"parallel": 1, "seq_AB": 1, "seq_BA": 1}
    assert groups["A"]["concurrent_runs"] == 1
    assert groups["B"]["status"] == "pilot/insufficient"
    stats = groups["A"]["metrics"]["model_requests"]
    assert (stats["n"], stats["median"], stats["min"], stats["max"]) == (3, 2, 2, 2)
    filtered = analyze(runs, tmp_path, execution_mode="parallel")
    assert sorted(r["run_id"] for r in filtered["runs"]) == ["a2", "b0"]
    table = ar.render_table(result)
    assert "PILOT n<3" in table and "seq_AB:1" in table


def paired(tmp_path, pair_id, a_out, b_out, mode="seq_AB", model="m", extra_b=False):
    def build(label, rid, out):
        records = [assistant(8, rid + "x", usage(1, 0, 0, out), [tool_use("Bash", rid + "t")])]
        if label == "B" and extra_b:
            records.append(assistant(9, rid + "y", usage(1, 0, 0, out), []))
        run = claude_run(tmp_path, records, run_id=rid, condition=label, pair_id=pair_id, execution_mode=mode,
                         model=model)
        run["transcript_path"] = write(tmp_path / rid / f"{SID}.jsonl", records)
        return run
    return [build("A", f"{pair_id}a", a_out), build("B", f"{pair_id}b", b_out)]


def test_pairs_deltas_second_label_minus_first_and_median(tmp_path):
    runs = paired(tmp_path, "p1", 10, 25) + paired(tmp_path, "p2", 10, 15, mode="seq_BA", extra_b=True)
    runs.reverse()  # input order must not matter: labels are sorted
    pairs = analyze(runs, tmp_path)["pairs"]
    assert [i["pair_id"] for i in pairs["items"]] == ["p1", "p2"]
    first = pairs["items"][0]
    assert first["labels"] == ["A", "B"] and first["deltas"]["tokens.output"] == 15
    assert first["deltas"]["model_requests"] == 0 and pairs["items"][1]["deltas"]["model_requests"] == 1
    cell = pairs["medians"][0]
    assert cell["delta"] == "B - A" and cell["n_pairs"] == 2
    assert cell["metrics"]["tokens.output"] == {"n": 2, "median": (15 + 20) / 2}
    assert "pairs m t (B - A, n=2)" in ar.render_table(analyze(runs, tmp_path))


def test_pairs_null_when_a_side_is_null_and_bad_pairs_skipped(tmp_path):
    runs = paired(tmp_path, "p1", 10, 25)
    runs[1]["transcript_path"] = str(tmp_path / "gone" / f"{SID}.jsonl")  # B side missing
    triple = paired(tmp_path, "p3", 1, 2) + [claude_run(tmp_path, run_id="p3c", condition="C", pair_id="p3")]
    same = [claude_run(tmp_path, run_id=f"s{i}", condition="A", pair_id="p4") for i in range(2)]
    result = analyze(runs + triple + same, tmp_path)["pairs"]
    assert result["items"][0]["deltas"]["tokens.output"] is None
    assert result["medians"][0]["metrics"]["tokens.output"] == {"n": 0, "median": None}
    assert {s["pair_id"] for s in result["skipped"]} == {"p3", "p4"}


def test_coordination_tool_calls_are_split_from_task_tools(tmp_path):
    blocks = [tool_use(n, f"i{k}") for k, n in enumerate(
        ["Bash", "mcp__orrery-mail__send_message", "mcp__orrery_mail__fetch_inbox", "agentstack.x", "Edit"])]
    run = one(claude_run(tmp_path, [assistant(8, "r", usage(1, 0, 0, 1), blocks)]), tmp_path)
    assert val(run, "tool_calls_total") == (5, None)
    assert val(run, "task_tool_calls") == (2, None) and val(run, "coordination_tool_calls") == (3, None)
    assert val(run, "tool_calls_by_name")[0]["mcp__orrery-mail__send_message"] == 1
    assert run["total_including_subagents"]["task_tool_calls"]["value"] == 2
    table = ar.render_table(analyze([claude_run(tmp_path, [assistant(8, "r", usage(1, 0, 0, 1), blocks)])], tmp_path))
    assert "task tools" in table


def test_reasoning_tokens_per_harness(tmp_path):
    rec = assistant(8, "r", dict(usage(1, 0, 0, 100), output_tokens_details={"thinking_tokens": 60}), [])
    again = assistant(9, "r", dict(usage(1, 0, 0, 100), output_tokens_details={"thinking_tokens": 60}), [])
    run = one(claude_run(tmp_path, [rec, again]), tmp_path)
    assert val(run, "tokens.reasoning") == (60, None)  # per-request max, a subset of output
    assert val(run, "tokens.output") == (100, None) and val(run, "tokens.output_incl_reasoning") == (100, None)
    assert val(one(claude_run(tmp_path, [assistant(8, "r", usage(1, 0, 0, 100), [])]), tmp_path),
               "tokens.reasoning") == (None, "missing")
    codex = one(codex_run(tmp_path, [
        codex_token(7, dict(usage_codex(1000, 400, 50), reasoning_output_tokens=20),
                    dict(usage_codex(1000, 400, 50), reasoning_output_tokens=20)),
        codex_token(9, dict(usage_codex(2200, 1000, 90), reasoning_output_tokens=45), {})]), tmp_path)
    assert val(codex, "tokens.reasoning") == (45, None)  # 20 + (45 - 20) from the cumulative difference
    assert val(codex, "tokens.output_incl_reasoning") == (90, None)
    agy = one(agy_run(tmp_path, [agy_step(2, usage_=(100, 0), out=20)]), tmp_path)
    assert val(agy, "tokens.reasoning") == (None, "unsupported")
    assert val(agy, "tokens.output_incl_reasoning") == (20, None)
    assert val(agy, "tokens.output") == (20, None)


def test_cli_json_out_and_only_out_is_written(tmp_path, capsys):
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"schema_version": 1, "runs": [claude_run(tmp_path)]}))
    before = {p for p in tmp_path.rglob("*")}
    out = tmp_path / "result.json"
    assert ar.main([str(manifest), "--json", "--out", str(out), "--home", str(tmp_path / "home")]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(out.read_text())
    assert {p for p in tmp_path.rglob("*")} - before == {out}
    assert ar.main([str(manifest), "--home", str(tmp_path)]) == 0
    assert "pilot" in capsys.readouterr().out.lower()


def sub_records(sid=SID, sidechain=True):
    def mark(record):
        return dict(record, isSidechain=sidechain, agentId="a1")
    return [
        mark({"type": "user", "sessionId": sid, "timestamp": ts(11), "message": {"content": "x"}}),
        {"type": "api-request", "sessionId": sid, "timestamp": ts(12)},
        {"type": "attachment"},
        mark(assistant(13, "sub_1", usage(1, 10, 5, 7), [tool_use("Grep", "s1")], sid=sid)),
        mark(assistant(13, "sub_1", usage(1, 10, 5, 7), [tool_use("Read", "s2")], sid=sid)),
    ]


def with_agent_call(tmp_path):
    records = claude_records() + [assistant(27, "req_3", usage(1, 1, 1, 1), [tool_use("Agent", "t4")])]
    return claude_run(tmp_path, records)


def sub_dir(run):
    return Path(run["transcript_path"]).parent / SID / "subagents"


def test_subagent_file_is_added_to_total_and_parent_only_is_kept(tmp_path):
    run = with_agent_call(tmp_path)
    write(sub_dir(run) / "agent-a1.jsonl", sub_records())
    result = one(run, tmp_path)
    assert val(result, "model_requests") == (3, None)  # metrics = parent only
    assert result["scope"] == {"total": "including_subagents", "subagent_files": 1}
    sub = result["subagents"]
    assert sub["files"] == 1 and sub["model_requests"]["value"] == 1
    assert sub["tool_calls_by_name"]["value"] == {"Grep": 1, "Read": 1}
    assert sub["tokens"]["output"]["value"] == 7  # duplicated usage not summed
    total = result["total_including_subagents"]
    assert total["model_requests"]["value"] == 4
    assert total["tool_calls_total"]["value"] == 4 + 2
    assert total["tokens"]["output"]["value"] == 70 + 1 + 7
    assert total["tokens"]["max_context"]["value"] == 203
    assert total["tokens"]["cumulative_input"]["value"] == 355 + 3 + 16
    group = analyze([run], tmp_path)["groups"][0]
    assert group["metrics"]["model_requests"]["median"] == 4
    assert group["scope"]["including_subagents"] == 1
    assert "incl.sub" in ar.render_table(analyze([run], tmp_path))


def test_foreign_session_subagent_file_is_ignored_with_warning(tmp_path):
    run = claude_run(tmp_path)
    write(sub_dir(run) / "agent-a1.jsonl", sub_records(sid="99999999-2222-3333-4444-555555555555"))
    write(sub_dir(run) / "agent-a2.jsonl", sub_records(sidechain=False))  # not a sidechain
    result = one(run, tmp_path)
    assert result["scope"]["subagent_files"] == 0 and result["subagents"]["ignored_files"] == 2
    assert "subagent_file_ignored_foreign" in result["warnings"]
    assert result["total_including_subagents"]["model_requests"]["value"] == 2  # no Agent call: parent total


def test_agent_call_without_subagent_file_has_missing_total(tmp_path):
    result = one(with_agent_call(tmp_path), tmp_path)
    assert result["total_including_subagents"]["model_requests"] == {"value": None, "reason": "missing"}
    assert result["total_including_subagents"]["tokens"]["output"]["reason"] == "missing"
    assert "subagent_files_missing" in result["warnings"]
    assert val(result, "model_requests") == (3, None)
    run = with_agent_call(tmp_path)
    write(sub_dir(run) / "agent-a1.jsonl", sub_records(sid="99999999-2222-3333-4444-555555555555"))
    assert one(run, tmp_path)["total_including_subagents"]["model_requests"]["reason"] == "missing"


def test_truncated_or_broken_subagent_file_nulls_the_total(tmp_path):
    run = with_agent_call(tmp_path)
    write(sub_dir(run) / "agent-a1.jsonl", sub_records(), tail=b'{"type":"assistant","ses')
    result = one(run, tmp_path)
    assert result["total_including_subagents"]["model_requests"] == {"value": None, "reason": "truncated"}
    assert result["total_including_subagents"]["tokens"]["output"]["reason"] == "truncated"
    assert val(result, "model_requests") == (3, None)  # the parent-only number stays, labelled by its own key
    run = claude_run(tmp_path)
    write(sub_dir(run) / "agent-a1.jsonl", sub_records()[:3] + [b"{broken"] + sub_records()[3:])
    assert one(run, tmp_path)["total_including_subagents"]["model_requests"]["reason"] == "invalid"


def test_subagent_symlink_dir_and_entries_are_not_followed(tmp_path):
    run = claude_run(tmp_path)
    real = tmp_path / "elsewhere"
    write(real / "agent-a1.jsonl", sub_records())
    (Path(run["transcript_path"]).parent / SID).mkdir()
    (Path(run["transcript_path"]).parent / SID / "subagents").symlink_to(real)
    result = one(run, tmp_path)
    assert result["scope"]["subagent_files"] == 0 and result["subagents"]["ignored_files"] == 1
    (Path(run["transcript_path"]).parent / SID / "subagents").unlink()
    (Path(run["transcript_path"]).parent / SID / "subagents").mkdir()
    (sub_dir(run) / "agent-a1.jsonl").symlink_to(real / "agent-a1.jsonl")
    assert one(run, tmp_path)["scope"]["subagent_files"] == 0


def test_codex_and_agy_spawn_tools_make_total_unsupported(tmp_path):
    body = [{"type": "response_item", "timestamp": ts(5),
             "payload": {"type": "function_call", "name": "spawn_agent", "call_id": "s"}},
            codex_token(7, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50))]
    result = one(codex_run(tmp_path, body), tmp_path)
    assert "subagent_scope_unsupported" in result["warnings"]
    assert result["total_including_subagents"]["model_requests"] == {"value": None, "reason": "unsupported"}
    assert val(result, "model_requests") == (1, None)
    result = one(agy_run(tmp_path, [agy_step(2, tools=["spawn_agent"])]), tmp_path)
    assert result["total_including_subagents"]["tokens"]["output"]["reason"] == "unsupported"
    plain = one(codex_run(tmp_path), tmp_path)
    assert plain["scope"]["total"] == "parent_only"
    assert plain["total_including_subagents"]["model_requests"]["value"] == 2


def late_claude():
    return claude_records() + [
        {"type": "user", "sessionId": SID, "timestamp": ts(40), "message": {"content": "post-task question"}},
        assistant(41, "req_late", usage(7, 7, 7, 7), [tool_use("Grep", "late1")]),
        {"type": "user", "sessionId": SID, "timestamp": ts(42), "message": {"content": [
            {"type": "tool_result", "tool_use_id": "late1", "is_error": True}]}},
    ]


def test_claude_window_drops_post_report_conversation(tmp_path):
    run = one(claude_run(tmp_path, late_claude()), tmp_path)  # report_sent_at = :30
    assert val(run, "model_requests") == (2, None)
    assert val(run, "tool_calls_total") == (3, None) and val(run, "tool_errors") == (1, None)
    assert val(run, "tokens.output") == (70, None)
    assert run["window"] == {"end_rule": "first_inbound_input_after_report_sent_at",
                             "records_excluded_after_window": 3}
    # the turn that sends the report keeps its tool results: a tool_result user record is not inbound input
    inside = claude_records() + [{"type": "user", "sessionId": SID, "timestamp": ts(31), "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t3", "is_error": True}]}}]
    run = one(claude_run(tmp_path, inside), tmp_path)
    assert val(run, "tool_errors") == (2, None) and run["window"]["records_excluded_after_window"] == 0


def test_claude_window_without_report_or_later_input_is_unchanged(tmp_path):
    no_report = one(claude_run(tmp_path, late_claude(), report_sent_at=None), tmp_path)
    assert val(no_report, "model_requests") == (3, None)
    assert no_report["window"] == {"end_rule": "whole_transcript:no_report_sent_at",
                                   "records_excluded_after_window": 0}
    none_later = one(claude_run(tmp_path), tmp_path)
    assert val(none_later, "model_requests") == (2, None)
    assert none_later["window"]["end_rule"] == "whole_transcript:no_inbound_input_after_report"


def test_claude_window_also_cuts_subagent_records(tmp_path):
    run = claude_run(tmp_path, late_claude())
    late_sub = sub_records() + [dict(assistant(50, "sub_late", usage(1, 1, 1, 1), [tool_use("Bash", "sl")]),
                                     isSidechain=True)]
    write(sub_dir(run) / "agent-a1.jsonl", late_sub)
    result = one(dict(run, report_sent_at="2026-12-07T06:00:30Z"), tmp_path)
    assert result["subagents"]["model_requests"]["value"] == 1
    assert result["window"]["records_excluded_after_window"] == 3 + 1


def test_codex_window_drops_post_report_turns(tmp_path):
    body = [
        {"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_started"}},
        {"type": "response_item", "timestamp": ts(5), "payload": {"type": "function_call", "name": "apply_patch",
                                                                 "call_id": "c2"}},
        codex_token(7, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50)),
        {"type": "event_msg", "timestamp": ts(30), "payload": {"type": "task_started"}},
        {"type": "response_item", "timestamp": ts(30), "payload": {"type": "message", "role": "user"}},
        {"type": "response_item", "timestamp": ts(31), "payload": {"type": "function_call", "name": "exec_command",
                                                                  "call_id": "late"}},
        codex_token(32, usage_codex(2500, 1300, 120), usage_codex(1500, 900, 70)),
    ]
    report = "2026-12-07T06:00:10Z"
    run = one(codex_run(tmp_path, body, report_sent_at=report), tmp_path)
    assert val(run, "model_requests") == (1, None) and val(run, "tool_calls_by_name") == ({"apply_patch": 1}, None)
    assert val(run, "tokens.output") == (50, None)
    assert run["window"]["records_excluded_after_window"] == 4
    assert val(one(codex_run(tmp_path, body), tmp_path), "model_requests") == (2, None)  # no report
    assert val(one(codex_run(tmp_path, body[:3], report_sent_at=report), tmp_path), "model_requests") == (1, None)


def test_agy_window_drops_post_report_steps(tmp_path):
    steps = [agy_step(0, "USER_INPUT", 3, None, source="USER_EXPLICIT"),
             agy_step(2, sec=10, usage_=(100, 0), out=20, tools=["read_file"]),
             agy_step(3, "GENERIC", 11, None, status="ERROR"),
             agy_step(20, "USER_INPUT", 40, None, source="USER_EXPLICIT"),
             agy_step(22, sec=41, usage_=(30, 100), out=10, tools=["run_command"]),
             agy_step(23, "GENERIC", 42, None, status="ERROR")]
    report = "2026-12-07T06:00:20Z"
    run = one(agy_run(tmp_path, steps, report_sent_at=report), tmp_path)
    assert val(run, "model_requests") == (1, None) and val(run, "tool_errors") == (1, None)
    assert val(run, "tool_calls_by_name") == ({"read_file": 1}, None)
    assert run["window"] == {"end_rule": "first_inbound_input_after_report_sent_at",
                             "records_excluded_after_window": 3}
    assert val(one(agy_run(tmp_path, steps), tmp_path), "model_requests") == (2, None)
    assert val(one(agy_run(tmp_path, steps[:3], report_sent_at=report), tmp_path), "model_requests") == (1, None)


def test_partial_tail_after_the_window_does_not_truncate(tmp_path):
    run = claude_run(tmp_path)
    write(Path(run["transcript_path"]), late_claude(), tail=b'{"type":"assistant","ses')
    result = one(run, tmp_path)
    assert val(result, "model_requests") == (2, None)


def test_agy_mcp_calls_are_classified_by_server(tmp_path):
    steps = [agy_step(1, sec=10, usage_=(10, 0), out=5)]
    steps[0]["tool_calls"] = [
        {"name": "call_mcp_tool", "args": {"ServerName": "orrery-mail", "ToolName": "send_message",
                                           "Arguments": {"body_md": "SECRET"}}},
        {"name": "call_mcp_tool", "args": {"ServerName": "other-server", "ToolName": "lookup"}},
        {"name": "call_mcp_tool", "args": {"Arguments": {}}},  # no server/tool names: stays a task tool
        {"name": "run_command", "args": {"x": "SECRET"}}]
    run = one(agy_run(tmp_path, steps), tmp_path)
    assert val(run, "coordination_tool_calls") == (1, None)
    assert val(run, "task_tool_calls") == (3, None)
    assert val(run, "tool_calls_by_name")[0]["mcp__orrery-mail__send_message"] == 1
    assert val(run, "tool_calls_by_name")[0]["mcp__other-server__lookup"] == 1
    assert "SECRET" not in json.dumps(run)


def test_work_start_source_and_operator_invalid_metrics(tmp_path):
    base = claude_run(tmp_path, report_sent_at="2026-12-07T06:10:00Z")
    run = one(base, tmp_path)
    assert run["timing"]["work_start_source"] == run["transcript"]["first_request_source"]
    assert val(run, "work_seconds")[1] is None
    flagged = dict(base, invalid_metrics={"work_seconds": "network outage", "nonsense": "x"})
    run = one(flagged, tmp_path)
    assert run["metrics"]["work_seconds"] == {"value": None, "reason": "invalid", "detail": "network outage"}
    assert val(run, "startup_seconds")[1] is None
    assert any("unknown metric" in w for w in run["warnings"])
    bad = one(dict(base, invalid_metrics={"work_seconds": 5}), tmp_path)
    assert bad["binding"]["status"] == "invalid"


def test_codex_cache_write_is_passed_through(tmp_path):
    records = [{"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_started"}},
               codex_token(7, usage_codex(1000, 400, 50, 100), usage_codex(1000, 400, 50, 100))]
    run = one(codex_run(tmp_path, records=records), tmp_path)
    assert val(run, "tokens.cache_write") == (100, None)
    assert val(run, "tokens.uncached_input") == (500, None)  # input - cached - cache_write


@pytest.mark.parametrize("first_write,second_write", [
    (None, None),
    (100, None),
    (None, 100),
    (0, 0),
    (100, 0),
    (100, 100),
])
def test_codex_uncached_input_requires_observed_write_for_every_request(tmp_path, first_write, second_write):
    first = usage_codex(1000, 400, 50, first_write)
    second = usage_codex(1000, 400, 50, second_write)
    if first_write is None:
        del first["cache_write_input_tokens"]
    if second_write is None:
        del second["cache_write_input_tokens"]
    observed = first_write is not None and second_write is not None
    total_write = first_write + second_write if observed else None
    total = usage_codex(2000, 800, 100, total_write)
    if not observed:
        del total["cache_write_input_tokens"]
    records = [codex_token(7, first, first), codex_token(15, total, second)]
    run = one(codex_run(tmp_path, records=records), tmp_path)
    assert val(run, "model_requests") == (2, None)
    assert val(run, "tokens.output") == (100, None)
    assert val(run, "tokens.cache_read") == (800, None)
    assert val(run, "tokens.cumulative_input") == (2000, None)
    assert val(run, "tokens.max_context") == (1000, None)
    assert val(run, "tokens.cache_write") == ((total_write, None) if observed else (None, "missing"))
    assert val(run, "tokens.uncached_input") == ((1200 - total_write, None) if observed else (None, "missing"))


def test_codex_exec_cells_count_nested_tool_calls(tmp_path):
    cell1 = ("const r = await Promise.all([tools.exec_command({cmd: `ls ${SECRET}`}),\\n"
             "  tools.exec_command({cmd: 'pwd'})]);\\n"
             "await tools.mcp__orrery_mail__send_message({body_md: 'SECRET'});")
    cell2 = "text(JSON.stringify(1 + 1));"  # a cell with no nested tool call
    records = [
        {"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_started"}},
        {"type": "response_item", "timestamp": ts(5), "payload": {
            "type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": cell1}},
        {"type": "response_item", "timestamp": ts(6), "payload": {
            "type": "custom_tool_call", "name": "exec", "call_id": "c2", "input": cell2}},
        {"type": "response_item", "timestamp": ts(7), "payload": {
            "type": "function_call", "name": "apply_patch", "call_id": "c3"}},
        codex_token(8, usage_codex(1000, 400, 50), usage_codex(1000, 400, 50))]
    run = one(codex_run(tmp_path, records=records), tmp_path)
    assert val(run, "tool_calls_by_name") == (
        {"apply_patch": 1, "exec_command": 2, "mcp__orrery_mail__send_message": 1}, None)
    assert val(run, "coordination_tool_calls") == (1, None)
    assert val(run, "task_tool_calls") == (3, None)
    assert val(run, "tool_cells") == (2, None)
    assert run["transcript"]["first_request_source"] == "task_started"
    assert run["timing"]["work_start_source"] == "task_started"
    assert "SECRET" not in json.dumps(run)
    other = one(claude_run(tmp_path), tmp_path)
    assert val(other, "tool_cells") == (None, "unsupported")
