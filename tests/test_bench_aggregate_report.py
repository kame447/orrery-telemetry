"""Anonymous supplied aggregate reports; no model, provider or transcript access."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("agent_runs", Path(__file__).resolve().parents[1]
                                              / "bench" / "agent_runs.py")
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)


def digest(n):
    return f"{n:064x}"


def arm(phase, number, harness="codex", **changes):
    basis = {"claude-code": "claude_request_ids", "codex": "codex_usage_advances",
             "agy": "agy_planner_steps"}[harness]
    item = dict(phase=phase, harness=harness, model="fixture-same-label", effort="high",
        origin="synthetic", source_status="complete", surface="direct_parentless",
        scope="parent_only", cache_stratum="warm", request_basis=basis,
        provider_write_basis="unknown", input_basis="includes_cache", output_basis="includes_reasoning", start_source="provider_receipt",
        provenance={**{key: digest(1) for key in ar.AGGREGATE_SHARED},
                    **{key: digest(number * 100 + i) for i, key in enumerate(ar.AGGREGATE_PER_RUN)}},
        quality=dict(tests_passed=7, tests_total=7, missing_changes=0, extra_changes=0,
                     unknown_hold=True, oracle_confirmed=True),
        metrics=dict(request_observations=ar.ok(11), physical_requests={"value": None, "reason": "unverified"},
                     input_tokens=ar.ok(150043), cache_read_tokens=ar.ok(100000),
                     cache_write_recorded_tokens=ar.ok(0), cache_write_provider_tokens={"value": None, "reason": "unverified"},
                     output_tokens=ar.ok(626)))
    item.update(changes)
    return item


def pair(a, b, name="fixture-pair", before="B", after="C1"):
    return dict(pair_id=name, before_phase=before, after_phase=after, before=a, after=b)


def report(*pairs):
    return ar.analyze_aggregate_report(dict(schema=ar.AGGREGATE_SCHEMA, pairs=list(pairs)))


def test_pairs_stay_within_each_harness_and_distinguish_missing_write():
    pairs = []
    for index, harness in enumerate(ar.HARNESSES):
        a, b = arm("B", 2*index+1, harness), arm("C1", 2*index+2, harness)
        b["metrics"]["input_tokens"] = ar.ok(140000)
        if harness == "agy":
            a["metrics"]["cache_read_tokens"] = ar.null("missing")
            a["metrics"]["cache_write_recorded_tokens"] = ar.null("unsupported")
        pairs.append(pair(a, b, harness))
    result = report(*pairs)
    assert result["evidence"] == "caller_supplied_only" and len(result["pairs"]) == 3
    for item in result["pairs"]:
        assert item["status"] == "synthetic_comparable"
        assert item["deltas"]["input_tokens"] == -10043
        assert item["delta_percent"]["input_tokens"] == round(-10043 * 100 / 150043, 6)
        assert item["delta_percent"]["cache_write_recorded_tokens"] is None
        assert item["deltas"]["request_observations"] == 0
        assert item["deltas"]["physical_requests"] is None
        assert item["deltas"]["cache_write_provider_tokens"] is None
        assert item["deltas"]["cache_write_recorded_tokens"] == (None if item["before"]["harness"] == "agy" else 0)
    assert result["pairs"][2]["deltas"]["cache_read_tokens"] is None


def test_missing_provenance_quality_and_incompatible_basis_hold():
    for field, value in (("effort", "medium"), ("scope", "including_subagents"),
                         ("cache_stratum", "cold"), ("input_basis", "raw_provider"),
                         ("start_source", "task_started")):
        a, b = arm("B", 1), arm("C1", 2, **{field: value})
        item, = report(pair(a, b))["pairs"]
        assert item["status"] == "hold_incomparable"
        assert all(delta is None for delta in item["deltas"].values())
    a, b = arm("B", 1), arm("C1", 2, "agy")
    assert report(pair(a, b))["pairs"][0]["status"] == "hold_incomparable"
    for field in ar.AGGREGATE_SHARED:
        a, b = arm("B", 1), arm("C1", 2)
        b["provenance"][field] = digest(999)
        assert report(pair(a, b))["pairs"][0]["status"] == "hold_incomparable"
    a, b = arm("B", 1), arm("C1", 2)
    b["provenance"]["revision_sha256"] = None
    assert report(pair(a, b))["pairs"][0]["status"] == "hold_missing_provenance"
    a, b = arm("B", 1), arm("C1", 2, source_status="incomplete")
    assert report(pair(a, b))["pairs"][0]["status"] == "hold_source_incomplete"
    for key, value in (("tests_passed", 6), ("missing_changes", None),
                       ("extra_changes", 1), ("unknown_hold", None), ("oracle_confirmed", False)):
        a, b = arm("B", 1), arm("C1", 2)
        b["quality"][key] = value
        result = report(pair(a, b))["pairs"][0]
        assert result["status"] == "hold_quality"
        assert result["after"]["metrics"] == b["metrics"]  # do not erase a failed arm's observations
        assert all(delta is None for delta in result["deltas"].values())


def test_historical_reference_missing_c_and_parentless_only_c3():
    a = arm("B", 1, origin="authorized_aggregate")
    a["provenance"]["revision_sha256"] = None
    result = report(pair(a, None))["pairs"][0]
    assert result["status"] == "not_measured"
    assert result["before"]["metrics"]["input_tokens"] == ar.ok(150043)
    assert result["after"] is None and all(delta is None for delta in result["deltas"].values())
    for surface in ("direct_narrow", "bridge_narrow"):
        before, after = arm("C2", 2, surface=surface), arm("C3", 3, surface=surface)
        assert report(pair(before, after, before="C2", after="C3"))["pairs"][0]["status"] == "not_applicable"
        assert report(pair(before, None, before="C2", after="C3"))["pairs"][0]["status"] == "not_applicable"
    before, after = arm("C2", 2), arm("C3", 3)
    assert report(pair(before, after, before="C2", after="C3"))["pairs"][0]["status"] == "synthetic_comparable"
    assert report(pair(after, None, before="C3", after="D"))["pairs"][0]["status"] == "not_measured"
    assert report(pair(after, arm("D", 4), before="C3", after="D"))["pairs"][0]["status"] == "hold_native_unimplemented"


def test_phase_chain_reuses_an_exact_arm_but_rejects_conflicts():
    a, b, c = arm("B", 1), arm("C1", 2), arm("C2", 3)
    b["metrics"]["input_tokens"] = ar.ok(140000)
    c["metrics"]["input_tokens"] = ar.ok(120000)
    p1, p2 = pair(a, b, "first"), pair(b, c, "second", before="C1", after="C2")
    result = report(p1, p2)
    assert [p["status"] for p in result["pairs"]] == ["synthetic_comparable"] * 2
    conflict = copy.deepcopy(b)
    conflict["metrics"]["input_tokens"] = ar.ok(1)
    with pytest.raises(ar.ManifestError, match="conflicting aggregate run"):
        report(p1, pair(conflict, c, "second", before="C1", after="C2"))
    c3 = arm("C3", 4)
    c3["metrics"]["input_tokens"] = ar.ok(100000)
    p3 = pair(c, c3, "third", before="C2", after="C3")
    both = report(p1, p2, p3, pair(a, c3, "total", before="B", after="C3"))["pairs"]
    assert [item["comparison"] for item in both] == ["stage", "stage", "stage", "cumulative"]
    assert both[-1]["deltas"]["input_tokens"] == -50043
    assert both[-1]["delta_percent"]["input_tokens"] == round(-50043 * 100 / 150043, 6)
    assert both[-1]["delta_percent"]["input_tokens"] != sum(item["delta_percent"]["input_tokens"] for item in both[:3])
    assert report(pair(a, None, before="B", after="D"))["pairs"][0]["status"] == "not_measured"
    assert report(pair(a, arm("D", 5), before="B", after="D"))["pairs"][0]["status"] == "hold_native_unimplemented"
    with pytest.raises(ar.ManifestError, match="declared comparison"):
        report(pair(b, c3, before="C1", after="C3"))


def test_invalid_counts_physical_claims_and_raw_fields_are_refused():
    for metric in (ar.ok(True), ar.ok(1.0), ar.ok(-1), ar.ok(2**53),
                   {"value": 1, "reason": "missing"}, {"value": None, "reason": None}):
        a, b = arm("B", 1), arm("C1", 2)
        b["metrics"]["input_tokens"] = metric
        with pytest.raises(ar.ManifestError):
            report(pair(a, b))
    a, b = arm("B", 1), arm("C1", 2)
    b["metrics"]["physical_requests"] = ar.ok(11)
    with pytest.raises(ar.ManifestError, match="physical requests"):
        report(pair(a, b))
    b = arm("C1", 2, request_basis="claude_request_ids")
    with pytest.raises(ar.ManifestError, match="harness"):
        report(pair(a, b))
    for key in ("transcript_path", "agent_name", "session_id", "request_id", "detail"):
        b = arm("C1", 2, **{key: "forbidden"})
        with pytest.raises(ar.ManifestError):
            report(pair(a, b))
    a, b = arm("B", 1, model="fixture-private-model", effort="fixture-private-effort"), arm(
        "C1", 2, model="fixture-private-model", effort="fixture-private-effort")
    private = report(pair(a, b, "fixture-private-pair"))
    rendered = json.dumps(private)
    assert "fixture-private" not in rendered and digest(1) not in rendered
    assert a["provenance"]["session_sha256"] not in rendered
    assert "provenance" not in private["pairs"][0]["before"]
    assert "pair_id" not in private["pairs"][0] and private["pairs"][0]["pair_index"] == 1
    assert "fixture-private" not in ar.render_aggregate_report(private)
    assert private["pairs"][0]["before"]["model"] == private["pairs"][0]["after"]["model"] == "model-1"


def test_provider_write_requires_declared_usage_receipt_and_unreused_binding():
    a,b=arm("B",1),arm("C1",2)
    b["metrics"]["cache_write_provider_tokens"] = ar.ok(0)
    with pytest.raises(ar.ManifestError, match="provider cache write"):
        report(pair(a,b))
    for item in (a,b):
        item["provider_write_basis"]="provider_usage_receipts"
        item["metrics"]["cache_write_provider_tokens"]=ar.ok(0)
    result=report(pair(a,b))["pairs"][0]
    assert result["status"]=="synthetic_comparable" and result["deltas"]["cache_write_provider_tokens"]==0
    assert "provider-write basis provider_usage_receipts" in ar.render_aggregate_report(report(pair(a,b)))
    b["provider_write_basis"]="unknown"
    b["metrics"]["cache_write_provider_tokens"]={"value":None,"reason":"unverified"}
    result=report(pair(a,b))["pairs"][0]
    assert result["status"]=="synthetic_comparable" and result["deltas"]["cache_write_provider_tokens"] is None
    for key in ("launch_sha256","session_sha256"):
        c,d=arm("C1",3),arm("C2",4)
        c["provenance"][key]=b["provenance"][key]
        with pytest.raises(ar.ManifestError, match="conflicting aggregate run"):
            report(pair(a,b),pair(c,d,"next",before="C1",after="C2"))
    c,d=arm("C2",3),arm("C3",4,surface="bridge_narrow")
    assert report(pair(c,d,before="C2",after="C3"))["pairs"][0]["status"]=="hold_incomparable"


def test_aggregate_cli_dispatch_without_any_transcript(monkeypatch, capsys):
    a, b = arm("B", 1), arm("C1", 2)
    manifest = dict(schema=ar.AGGREGATE_SCHEMA, pairs=[pair(a, b)])
    def forbidden(*_a, **_kw):
        pytest.fail("aggregate mode must not analyze a transcript")
    monkeypatch.setattr(ar, "load_manifest", lambda path, *, strict: manifest if strict else forbidden())
    monkeypatch.setattr(ar, "analyze_manifest", forbidden)
    monkeypatch.setattr(ar, "Reader", forbidden)
    assert ar.main(["fixture.json", "--aggregate-report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ar.analyze_aggregate_report(manifest)
    assert ar.main(["fixture.json", "--aggregate-report"]) == 0
    table = capsys.readouterr().out
    assert "physical_requests: unverified -> unverified; delta -" in table
    assert "cache_write_recorded_tokens: 0 -> 0; delta 0" in table
    assert "cache_write_provider_tokens: unverified" in table and "synthetic_comparable" in table
    assert "provider-write basis unknown" in table


def test_strict_aggregate_json_rejects_duplicate_keys_and_nonfinite(tmp_path):
    path = tmp_path / "aggregate.json"
    for raw in ('{"schema":"first","schema":"second"}', '{"value":NaN}'):
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(ar.ManifestError):
            ar.load_manifest(path, strict=True)
    path.write_text('{"schema":"first","schema":"second"}', encoding="utf-8")
    assert ar.load_manifest(path) == {"schema": "second"}  # legacy reader unchanged
