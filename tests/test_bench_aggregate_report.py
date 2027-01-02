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


def cohort(number, baseline="recreated"):
    return {"id": digest(number), "baseline": baseline}


def cohort_arm(phase, number, group, **changes):
    return arm(phase, number, cohort=copy.deepcopy(group), **changes)


def cohort_pair(a, b, name, group, before="B-recreated", after="C1"):
    exposure = None
    if a is not None and b is not None and after in ar.AGGREGATE_EXPOSURE_ROUTES and (
            (before, after) in (*ar.AGGREGATE_TRANSITIONS, *ar.AGGREGATE_RECREATED_TRANSITIONS)):
        component = ("C1", "C2", "C3").index(after) + 1
        routes, _ = ar.AGGREGATE_EXPOSURE_ROUTES[after]
        exposure = {side: dict(status="verified", route=route, subject_sha256=digest(800 + component),
                               witness_sha256=digest(8000 + component + 10 * int(item["provenance"]["run_sha256"], 16)))
                    for side, route, item in zip(("before", "after"), routes, (a, b))}
    return dict(pair(a, b, name, before=before, after=after), cohort=copy.deepcopy(group), exposure=exposure)


def cohort_report(*pairs):
    return ar.analyze_aggregate_report(dict(schema=ar.AGGREGATE_COHORT_SCHEMA, pairs=list(pairs)))


def test_recreated_cohort_uses_its_own_measured_baseline_and_endpoint():
    history, recreated = cohort(900, "historical"), cohort(901)
    historical_a, historical_b = cohort_arm("A", 1, history), cohort_arm("B", 2, history)
    historical_a["metrics"]["input_tokens"] = ar.ok(249422)
    historical_b["provenance"]["revision_sha256"] = None
    before = [cohort_arm(phase, n, recreated) for n, phase in
              enumerate(("B-recreated", "C1", "C2", "C3"), 3)]
    for item, tokens in zip(before, (100, 95, 80, 70)):
        item["metrics"]["input_tokens"] = ar.ok(tokens)
    b, c1, c2, c3 = before
    pairs = [
        cohort_pair(historical_a, historical_b, "private-historical", history, "A", "B"),
        cohort_pair(b, c1, "private-first", recreated),
        cohort_pair(c1, c2, "private-second", recreated, "C1", "C2"),
        cohort_pair(c2, c3, "private-third", recreated, "C2", "C3"),
        cohort_pair(b, c2, "private-total-two", recreated, "B-recreated", "C2"),
        cohort_pair(b, c3, "private-total-three", recreated, "B-recreated", "C3"),
    ]
    snapshot = copy.deepcopy(pairs)
    result = cohort_report(*pairs)
    assert pairs == snapshot
    assert result["schema"] == ar.AGGREGATE_COHORT_SCHEMA
    items = result["pairs"]
    assert [x["cohort_index"] for x in items] == [1, 2, 2, 2, 2, 2]
    assert [x["baseline"] for x in items] == ["historical"] + ["recreated"] * 5
    assert [x["status"] for x in items] == ["hold_missing_provenance"] + ["synthetic_comparable"] * 5
    assert [x["comparison"] for x in items] == ["stage"] * 4 + ["cumulative"] * 2
    assert [x["deltas"]["input_tokens"] for x in items] == [None, -5, -15, -10, -20, -30]
    assert items[0]["after"]["metrics"]["input_tokens"] == ar.ok(150043)
    assert items[-1]["before"]["phase"] == "B-recreated"
    assert items[-1]["delta_percent"]["input_tokens"] == -30.0
    assert items[-1]["delta_percent"]["input_tokens"] != sum(x["delta_percent"]["input_tokens"] for x in items[1:4])
    for shown in (json.dumps(result), ar.render_aggregate_report(result)):
        assert history["id"] not in shown and recreated["id"] not in shown
        assert "private-" not in shown and "fixture-same-label" not in shown
    assert "cohort" not in items[-1]["before"]
    assert "cohort 2 recreated" in ar.render_aggregate_report(result)
    with pytest.raises(ar.ManifestError, match="duplicate aggregate cohort contrast"):
        cohort_report(*pairs, cohort_pair(b, c3, "duplicate", recreated, "B-recreated", "C3"))
    old_b, old_c1 = arm("B", 1), arm("C1", 2)
    assert len(report(pair(old_b, old_c1, "one"), pair(old_b, old_c1, "two"))["pairs"]) == 2


def test_cohort_rejects_cross_series_mixing_and_phase_aliases():
    h, g, other = cohort(900, "historical"), cohort(901), cohort(902)
    b, c1 = cohort_arm("B-recreated", 1, g), cohort_arm("C1", 2, g)
    hist = cohort_arm("B", 3, h)
    with pytest.raises(ar.ManifestError, match="different cohort"):
        cohort_report(cohort_pair(b, cohort_arm("C1", 4, other), "mix", g))
    with pytest.raises(ar.ManifestError, match="different cohort"):
        cohort_report(cohort_pair(hist, c1, "historical-mix", h, "B", "C1"))
    for item in (
        cohort_pair(cohort_arm("B", 3, g), c1, "wrong-type", g, "B", "C1"),
        cohort_pair(cohort_arm("B-recreated", 1, h), cohort_arm("C1", 2, h), "wrong-type", h),
        cohort_pair(cohort_arm("A", 3, g), b, "wrong-type", g, "A", "B-recreated"),
    ):
        with pytest.raises(ar.ManifestError, match="declared comparison"):
            cohort_report(item)
    alias = dict(g, baseline="historical")
    with pytest.raises(ar.ManifestError, match="conflicting aggregate cohort baseline"):
        cohort_report(cohort_pair(b, c1, "first", g),
                      cohort_pair(cohort_arm("A", 5, alias), cohort_arm("B", 6, alias),
                                  "aliased", alias, "A", "B"))
    for invalid in (None, {"id": "private-label", "baseline": "recreated"}, dict(g, baseline="other")):
        item = cohort_pair(b, c1, "invalid", g)
        item["cohort"] = invalid
        with pytest.raises(ar.ManifestError):
            cohort_report(item)
    with pytest.raises(ar.ManifestError):
        report(cohort_pair(b, c1, "v2-on-v1", g))
    legacy = report(pair(arm("B", 1), arm("C1", 2)))["pairs"][0]
    assert "cohort_index" not in legacy and "baseline" not in legacy


def test_cohort_rejects_endpoint_substitution_and_reused_identity():
    g, other = cohort(901), cohort(902)
    b, c1, c2, c3 = [cohort_arm(phase, n, g) for n, phase in
                      enumerate(("B-recreated", "C1", "C2", "C3"), 1)]
    first = cohort_pair(b, c1, "one", g)
    last = cohort_pair(c2, c3, "three", g, "C2", "C3")
    other_c3 = cohort_arm("C3", 5, g)
    with pytest.raises(ar.ManifestError, match="conflicting aggregate cohort phase"):
        cohort_report(first, last, cohort_pair(b, other_c3, "substitute", g, "B-recreated", "C3"))
    with pytest.raises(ar.ManifestError, match="conflicting aggregate cohort phase"):
        cohort_report(first, cohort_pair(None, c2, "absent", g, "C1", "C2"))
    for key in ("run_sha256", "launch_sha256", "session_sha256"):
        alt_b, alt_c = cohort_arm("B-recreated", 6, other), cohort_arm("C1", 7, other)
        alt_b["provenance"][key] = b["provenance"][key]
        with pytest.raises(ar.ManifestError, match="conflicting aggregate run"):
            cohort_report(first, cohort_pair(alt_b, alt_c, "reused", other))
    result = cohort_report(first, cohort_pair(cohort_arm("B-recreated", 6, other),
                                               cohort_arm("C1", 7, other), "separate", other))
    assert [x["cohort_index"] for x in result["pairs"]] == [1, 2]


def test_cohort_checks_known_conditions_across_disconnected_stage_pairs():
    g = cohort(901)
    first = cohort_pair(cohort_arm("B-recreated", 1, g), cohort_arm("C1", 2, g), "one", g)
    for key, replacement in (("harness", "agy"), ("model", "alternate"),
                             ("effort", "low"), ("surface", "bridge_narrow"),
                             ("scope", "including_subagents"), ("cache_stratum", "cold"),
                             ("fixture_sha256", digest(999))):
        options = {"harness": replacement} if key == "harness" else {}
        c2, c3 = cohort_arm("C2", 3, g, **options), cohort_arm("C3", 4, g, **options)
        for item in (c2, c3):
            target = item["provenance"] if key in ar.AGGREGATE_SHARED else item
            target[key] = replacement
        with pytest.raises(ar.ManifestError, match="incompatible aggregate cohort evidence"):
            cohort_report(first, cohort_pair(c2, c3, "disconnected", g, "C2", "C3"))


def test_cohort_direct_endpoint_never_sums_or_guesses_missing_intermediate():
    g = cohort(901)
    b, c1, c2 = [cohort_arm(phase, n, g) for n, phase in enumerate(("B-recreated", "C1", "C2"), 1)]
    b["metrics"]["input_tokens"], c2["metrics"]["input_tokens"] = ar.ok(100), ar.ok(80)
    total = cohort_pair(b, c2, "direct", g, "B-recreated", "C2")
    for intermediate in (None, dict(c1, source_status="incomplete")):
        result = cohort_report(cohort_pair(b, intermediate, "one", g),
                               cohort_pair(intermediate, c2, "two", g, "C1", "C2"), total)
        first, second, endpoint = result["pairs"]
        assert first["status"] == second["status"] == (
            "not_measured" if intermediate is None else "hold_source_incomplete")
        assert first["deltas"]["input_tokens"] is None and second["deltas"]["input_tokens"] is None
        assert endpoint["status"] == "synthetic_comparable" and endpoint["comparison"] == "cumulative"
        assert endpoint["deltas"]["input_tokens"] == -20
    narrow = cohort_arm("B-recreated", 4, g, surface="bridge_narrow")
    assert cohort_report(cohort_pair(narrow, None, "narrow", g, "B-recreated", "C3"))["pairs"][0]["status"] == "not_applicable"
    d = cohort_arm("D", 5, g)
    assert cohort_report(cohort_pair(b, d, "native", g, "B-recreated", "D"))["pairs"][0]["status"] == "hold_native_unimplemented"
    b["metrics"]["input_tokens"] = ar.ok(0)
    endpoint = cohort_report(total)["pairs"][0]
    assert endpoint["deltas"]["input_tokens"] == 80 and endpoint["delta_percent"]["input_tokens"] is None
    c2["metrics"]["input_tokens"] = ar.null("missing")
    endpoint = cohort_report(total)["pairs"][0]
    assert endpoint["after"]["metrics"]["input_tokens"] == ar.null("missing")
    assert endpoint["deltas"]["input_tokens"] is None


def test_cohort_stage_delta_requires_matched_actual_route_witnesses():
    group = cohort(901)
    for i, (first, second) in enumerate((("B-recreated", "C1"), ("C1", "C2"), ("C2", "C3")), 1):
        a, b = cohort_arm(first, i, group), cohort_arm(second, i + 1, group)
        item = cohort_pair(a, b, "stage", group, first, second)
        result = cohort_report(item)["pairs"][0]
        assert result["status"] == "synthetic_comparable"
        assert result["attribution"] == "caller_declared_verified_exposure" and result["exposure_status"] == "verified"
        assert result["deltas"]["input_tokens"] == 0  # exposure does not guarantee savings
        for witness in item["exposure"].values():
            assert all(witness[key] not in json.dumps(result) for key in ("subject_sha256", "witness_sha256"))
        assert "caller_declared_verified_exposure" in ar.render_aggregate_report(cohort_report(item))

        absent = dict(item, exposure=None)
        assert cohort_report(absent)["pairs"][0]["status"] == "hold_exposure_unknown"
        for field, replacement, verdict in (
            ("status", "eligible", "hold_exposure_unknown"),
            ("status", "unknown", "hold_exposure_unknown"),
            ("route", "unknown", "hold_exposure_unknown"),
            ("subject_sha256", None, "hold_exposure_unknown"),
            ("witness_sha256", None, "hold_exposure_unknown"),
            ("subject_sha256", digest(999), "hold_exposure_mismatch"),
            ("witness_sha256", item["exposure"]["before"]["witness_sha256"], "hold_exposure_mismatch"),
            ("route", item["exposure"]["before"]["route"], "hold_exposure_mismatch"),
        ):
            changed = copy.deepcopy(item)
            changed["exposure"]["after"][field] = replacement
            got = cohort_report(changed)["pairs"][0]
            assert got["status"] == got["exposure_status"] == verdict
            assert got["attribution"] == "unattributed" and all(v is None for v in got["deltas"].values())

        _, ineligible = ar.AGGREGATE_EXPOSURE_ROUTES[second]
        observed_na = copy.deepcopy(item)
        route = "known_unmatched_description" if second == "C3" else ineligible[0]
        observed_na["exposure"]["before"].update(status="not_applicable", route=route)
        assert cohort_report(observed_na)["pairs"][0]["status"] == "hold_exposure_mismatch"
        observed_na["exposure"]["after"].update(status="not_applicable", route=route)
        na = cohort_report(observed_na)["pairs"][0]
        assert na["status"] == "not_applicable" and all(v is None for v in na["deltas"].values())
        if second == "C3":
            observed_na["exposure"]["after"]["route"] = "narrow_surface"
            with pytest.raises(ar.ManifestError, match="conflicts with parentless surface"):
                cohort_report(observed_na)
        else:
            observed_na["exposure"]["after"]["route"] = ineligible[1]
            assert cohort_report(observed_na)["pairs"][0]["status"] == "hold_exposure_mismatch"

        for field, replacement in (("route", "fixture-private-route"), ("witness_sha256", "fixture-private-id"),
                                   ("unexpected", "fixture-private-extra")):
            invalid = copy.deepcopy(item)
            invalid["exposure"]["after"][field] = replacement
            with pytest.raises(ar.ManifestError):
                cohort_report(invalid)
        with pytest.raises(ar.ManifestError, match="no measured arm"):
            cohort_report(dict(item, before=None))
        partial = copy.deepcopy(item)
        partial["before"]["source_status"] = "incomplete"
        assert cohort_report(partial)["pairs"][0]["status"] == "hold_source_incomplete"
        partial = copy.deepcopy(item)
        partial["before"]["quality"]["oracle_confirmed"] = False
        assert cohort_report(partial)["pairs"][0]["status"] == "hold_quality"
        if second == "C3":
            for surface in ("direct_narrow", "bridge_narrow"):
                narrow = copy.deepcopy(item)
                narrow["before"]["surface"] = narrow["after"]["surface"] = surface
                with pytest.raises(ar.ManifestError, match="conflicts with narrow surface"):
                    cohort_report(narrow)
                for witness in narrow["exposure"].values():
                    witness.update(status="not_applicable", route="known_unmatched_description")
                with pytest.raises(ar.ManifestError, match="conflicts with narrow surface"):
                    cohort_report(narrow)
                for witness in narrow["exposure"].values():
                    witness["route"] = "narrow_surface"
                result = cohort_report(narrow)["pairs"][0]
                assert result["status"] == result["exposure_status"] == "not_applicable"
                narrow["exposure"] = None
                assert cohort_report(narrow)["pairs"][0]["status"] == "not_applicable"


def test_cohort_endpoint_only_and_unknown_cache_stratum_never_infer_exposure():
    group = cohort(901)
    b, c1, c2 = [cohort_arm(phase, n, group) for n, phase in enumerate(("B-recreated", "C1", "C2"), 1)]
    b["metrics"]["input_tokens"], c2["metrics"]["input_tokens"] = ar.ok(100), ar.ok(80)
    first = cohort_pair(b, c1, "first", group)
    total = cohort_pair(b, c2, "direct", group, "B-recreated", "C2")
    result = cohort_report(dict(first, exposure=None), total)["pairs"]
    assert result[0]["status"] == "hold_exposure_unknown" and result[0]["deltas"]["input_tokens"] is None
    assert result[1]["status"] == "synthetic_comparable" and result[1]["deltas"]["input_tokens"] == -20
    assert result[1]["attribution"] == "endpoint_only" and result[1]["exposure_status"] == "not_required"
    with pytest.raises(ar.ManifestError, match="only to adjacent"):
        cohort_report(dict(total, exposure=first["exposure"]))
    # A fresh distinct session can still have substantial cached input.
    b["metrics"]["cache_read_tokens"] = ar.ok(90)
    b["cache_stratum"] = c1["cache_stratum"] = "unknown"
    held = cohort_report(first)["pairs"][0]
    assert held["status"] == "hold_missing_provenance" and all(v is None for v in held["deltas"].values())
    assert held["before"]["metrics"]["cache_read_tokens"] == ar.ok(90)
    legacy = report(pair(arm("B", 1), arm("C1", 2)))["pairs"][0]
    assert "attribution" not in legacy and "exposure" not in legacy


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


def source_result_and_evidence():
    import hashlib

    runs = []
    specs = []
    for i, phase in enumerate(("B", "C1", "C2", "C3")):
        scope = {"model_requests": ar.ok(11 - i),
                 "tokens": {"cumulative_input": ar.ok(150043 - i * 10000),
                            "cache_read": ar.ok(100000), "cache_write": ar.ok(0),
                            "output_incl_reasoning": ar.ok(626)}}
        runs.append(dict(run_id=f"fixture-private-run-{i}", session_id=f"fixture-private-session-{i}",
                         condition=phase, task_id="fixture-private-task", execution_mode="seq_AB", harness="codex", model="fixture-private-model", effort="fixture-private-effort",
                         transcript_path="/fixture-private/path", workdir="/fixture-private/work", concurrent=False,
                         scope={"total": "parent_only"}, metrics={"model_requests": ar.ok(999)},
                         total_including_subagents=scope, errors=[], warnings=[], binding={"status": "bound"},
                         transcript={"bad_lines": 0, "first_request_source": "task_started"},
                         timing={"work_start_source": "task_started", "work_end_source": "report_sent_at"},
                         window={"end_rule": "whole_transcript:no_inbound_input_after_report"},
                         outcome=dict(tests_passed=7, tests_total=7, missing_changes=0, extra_changes=0)))
        specs.append(dict(run_index=i, expected_condition=phase, origin="synthetic", source_status="complete",
                          surface="direct_parentless", cache_stratum="warm", unknown_hold=True, oracle_confirmed=True,
                          provenance=arm(phase, i+1)["provenance"]))
    result = dict(schema_version=1, runs=runs, groups=[], pairs={})
    pairs = [dict(before_phase=a, after_phase=b, before=specs[i], after=specs[i+1])
             for i, (a,b) in enumerate(zip(("B","C1","C2"), ("C1","C2","C3")))]
    pairs.append(dict(before_phase="B", after_phase="C3", before=specs[0], after=specs[3]))
    sidecar = dict(schema=ar.AGGREGATE_EVIDENCE_SCHEMA, pairs=pairs)

    def bind():
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                             allow_nan=False).encode("ascii")
        sidecar["result_sha256"] = hashlib.sha256(encoded).hexdigest()
    bind()
    return result, sidecar, bind


def prepare_fixture(result, sidecar):
    import hashlib
    raw = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                     allow_nan=False).encode("ascii")
    return ar.prepare_aggregate_manifest(result, sidecar, result_sha256=hashlib.sha256(raw).hexdigest())


def test_prepare_aggregate_projects_only_supplied_total_metrics_and_exact_arms():
    result, sidecar, _ = source_result_and_evidence()
    manifest = prepare_fixture(result, sidecar)
    assert "fixture-private" not in json.dumps(manifest)
    assert "result_sha256" not in manifest
    assert manifest["pairs"][0]["before"] == manifest["pairs"][-1]["before"]
    assert manifest["pairs"][2]["after"] == manifest["pairs"][-1]["after"]
    before = manifest["pairs"][0]["before"]
    assert before["metrics"]["request_observations"] == ar.ok(11)  # no parent fallback
    assert before["metrics"]["cache_write_recorded_tokens"] == ar.ok(0)
    assert before["metrics"]["cache_write_provider_tokens"] == {"value": None, "reason": "unverified"}
    assert before["metrics"]["physical_requests"] == {"value": None, "reason": "unverified"}
    report_data = ar.analyze_aggregate_report(manifest)
    assert "fixture-private" not in json.dumps(report_data)
    assert [p["status"] for p in report_data["pairs"]] == ["synthetic_comparable"]*4
    assert report_data["pairs"][-1]["deltas"]["input_tokens"] == -30000
    assert report_data["pairs"][-1]["delta_percent"]["input_tokens"] == round(-30000*100/150043, 6)

    for harness, basis, start, output_basis in (
            ("claude-code", "claude_request_ids", "api-request", "includes_reasoning"),
            ("agy", "agy_planner_steps", "first_step", "raw_provider")):
        result, sidecar, bind = source_result_and_evidence()
        for run in result["runs"]:
            run["harness"] = harness
            run["transcript"]["first_request_source"] = start
            run["timing"]["work_start_source"] = start
            if harness == "agy":
                run["total_including_subagents"]["tokens"]["cache_write"] = ar.null("unsupported")
        bind()
        before = prepare_fixture(result, sidecar)["pairs"][0]["before"]
        assert before["request_basis"] == basis and before["output_basis"] == output_basis
        assert before["metrics"]["physical_requests"]["value"] is None
        assert before["metrics"]["cache_write_provider_tokens"]["value"] is None
        if harness == "agy":
            assert before["metrics"]["cache_write_recorded_tokens"] == ar.null("unsupported")


def test_prepare_aggregate_holds_unproven_source_without_parent_fallback():
    result, sidecar, bind = source_result_and_evidence()
    run = result["runs"][0]
    run["warnings"] = ["fixture-private warning"]
    run["total_including_subagents"]["tokens"]["cache_write"] = {
        "value": None, "reason": "invalid", "detail": "fixture-private explanation"}
    run["total_including_subagents"]["model_requests"] = ar.ok(True)
    sidecar["pairs"][0]["before"]["provenance"]["revision_sha256"] = None
    bind()
    manifest = prepare_fixture(result, sidecar)
    before = manifest["pairs"][0]["before"]
    assert before["source_status"] == "incomplete"
    assert before["metrics"]["request_observations"] == ar.null("invalid")
    assert before["metrics"]["cache_write_recorded_tokens"] == ar.null("invalid")
    assert "fixture-private" not in json.dumps(manifest)
    assert ar.analyze_aggregate_report(manifest)["pairs"][0]["status"] == "hold_source_incomplete"
    run["warnings"] = []
    run["scope"]["total"] = "unavailable"
    run["total_including_subagents"] = {}
    bind()
    before = prepare_fixture(result, sidecar)["pairs"][0]["before"]
    assert before["scope"] == "unknown" and before["metrics"]["request_observations"] == ar.null("missing")


@pytest.mark.parametrize("metric,expected", [
    pytest.param(..., ar.null("missing"), id="absent-metric"),
    pytest.param(None, ar.null("missing"), id="null-metric"),
    pytest.param({"value": 0}, ar.null("invalid"), id="missing-reason"),
    pytest.param({"reason": "missing"}, ar.null("invalid"), id="missing-value"),
    pytest.param({}, ar.null("invalid"), id="empty-record"),
    pytest.param({"value": 0, "reason": None, "detail": "fixture-private detail"},
                 ar.ok(0), id="observed-zero"),
    pytest.param({"value": None, "reason": "missing", "detail": "fixture-private detail"},
                 ar.null("missing"), id="explicit-missing"),
    pytest.param({"value": None, "reason": "invalid", "detail": "fixture-private detail"},
                 ar.null("invalid"), id="explicit-invalid"),
])
def test_prepare_aggregate_preserves_only_complete_metric_records(metric, expected):
    result, sidecar, bind = source_result_and_evidence()
    tokens = result["runs"][0]["total_including_subagents"]["tokens"]
    if metric is ...:
        del tokens["cache_write"]
    else:
        tokens["cache_write"] = metric
    bind()
    manifest = prepare_fixture(result, sidecar)
    before = manifest["pairs"][0]["before"]
    assert before["source_status"] == "complete"
    assert before["metrics"]["cache_write_recorded_tokens"] == expected
    assert "fixture-private" not in json.dumps(manifest)
    report = ar.analyze_aggregate_report(manifest)["pairs"][0]
    assert report["status"] == "synthetic_comparable"
    assert report["deltas"]["input_tokens"] == -10000
    assert report["deltas"]["cache_write_recorded_tokens"] == (0 if expected == ar.ok(0) else None)
    assert report["delta_percent"]["cache_write_recorded_tokens"] is None

    # Whole-source uncertainty is independent of the individual metric shape.
    sidecar["pairs"][0]["before"]["source_status"] = "unknown"
    held = ar.analyze_aggregate_report(prepare_fixture(result, sidecar))["pairs"][0]
    assert held["status"] == "hold_source_incomplete"
    assert held["before"]["metrics"] == report["before"]["metrics"]
    assert all(value is None for value in held["deltas"].values())
    assert all(value is None for value in held["delta_percent"].values())


def test_prepare_aggregate_rejects_mismatched_or_conflicting_evidence():
    result, sidecar, bind = source_result_and_evidence()
    result["runs"][0]["condition"] = "different"
    with pytest.raises(ar.ManifestError, match="does not match"):
        prepare_fixture(result, sidecar)
    bind()
    with pytest.raises(ar.ManifestError, match="condition"):
        prepare_fixture(result, sidecar)
    result, sidecar, bind = source_result_and_evidence()
    result["runs"][1]["session_id"] = result["runs"][0]["session_id"]
    bind()
    with pytest.raises(ar.ManifestError, match="invalid or reused"):
        prepare_fixture(result, sidecar)
    result, sidecar, bind = source_result_and_evidence()
    result["runs"][1]["task_id"] = "different-task"
    bind()
    with pytest.raises(ar.ManifestError, match="task or execution mode"):
        prepare_fixture(result, sidecar)
    result, sidecar, _ = source_result_and_evidence()
    duplicate = copy.deepcopy(sidecar["pairs"][-1]["before"])
    duplicate["cache_stratum"] = "cold"
    sidecar["pairs"][-1]["before"] = duplicate
    with pytest.raises(ar.ManifestError, match="conflicting aggregate source run evidence"):
        prepare_fixture(result, sidecar)


def test_prepare_aggregate_cli_uses_only_supplied_inputs(monkeypatch, capsys):
    result, sidecar, _ = source_result_and_evidence()
    calls = []

    def read(path, *, strict, fingerprint=False):
        assert strict
        calls.append(path)
        if path == "source.json":
            assert fingerprint
            return result, sidecar["result_sha256"]
        assert not fingerprint and path == "sidecar.json"
        return sidecar

    def forbidden(*args, **kwargs):
        pytest.fail("preparation must not open a transcript")

    monkeypatch.setattr(ar, "load_manifest", read)
    monkeypatch.setattr(ar, "analyze_manifest", forbidden)
    monkeypatch.setattr(ar, "Reader", forbidden)
    assert ar.main(["source.json", "--prepare-aggregate", "--evidence-sidecar", "sidecar.json"]) == 0
    assert calls == ["source.json", "sidecar.json"]
    assert json.loads(capsys.readouterr().out) == prepare_fixture(result, sidecar)


def test_prepare_aggregate_fingerprint_is_exact_supplied_file_bytes(tmp_path):
    import hashlib

    path = tmp_path / "source.json"
    raw = b'{"schema":"fixture"}\n'
    path.write_bytes(raw)
    parsed, digest = ar.load_manifest(path, strict=True, fingerprint=True)
    assert parsed == {"schema": "fixture"}
    assert digest == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ar.ManifestError, match="requires strict JSON"):
        ar.load_manifest(path, fingerprint=True)


def source_result_and_cohort_evidence():
    result, sidecar, bind = source_result_and_evidence()
    cohort = {"id": digest(9000), "baseline": "recreated"}
    result["runs"][0]["condition"] = "B-recreated"
    sidecar["schema"] = "agent_run_aggregate_evidence_v2"
    routes = (
        ("ordinary_long_preview_2000", "ordinary_long_preview_256"),
        ("broad_fetch_full_target", "exact_id_fetch_full_target"),
        ("parentless_known_full_descriptions", "parentless_known_compact_descriptions"),
    )
    for i, item in enumerate(sidecar["pairs"]):
        item["cohort"] = dict(cohort)
        if item["before_phase"] == "B":
            item["before_phase"] = "B-recreated"
        for phase, key in ((item["before_phase"], "before"), (item["after_phase"], "after")):
            spec = item[key]
            spec["expected_condition"] = phase
            spec["cohort"] = dict(cohort)
        item["exposure"] = None if i == 3 else {
            key: {"status": "verified", "route": route, "subject_sha256": digest(9100+i),
                  "witness_sha256": digest(9200+2*i+j)}
            for j, (key, route) in enumerate(zip(("before", "after"), routes[i]))
        }
    bind()
    return result, sidecar, bind


def test_prepare_aggregate_v2_recreated_cohort_and_explicit_exposure():
    result, sidecar, _ = source_result_and_cohort_evidence()
    manifest = prepare_fixture(result, sidecar)
    assert manifest["schema"] == "paired_agent_usage_v2"
    for actual, supplied in zip(manifest["pairs"], sidecar["pairs"]):
        assert actual["cohort"] == supplied["cohort"]
        assert actual["exposure"] == supplied["exposure"]
        assert actual["before"]["cohort"] == actual["after"]["cohort"] == actual["cohort"]
    assert manifest["pairs"][0]["before"]["phase"] == "B-recreated"
    assert manifest["pairs"][0]["before"] == manifest["pairs"][-1]["before"]
    assert manifest["pairs"][2]["after"] == manifest["pairs"][-1]["after"]
    assert "fixture-private" not in json.dumps(manifest)
    report_data = ar.analyze_aggregate_report(manifest)
    assert [p["status"] for p in report_data["pairs"]] == ["synthetic_comparable"]*4
    assert [p["exposure_status"] for p in report_data["pairs"]] == ["verified"]*3 + ["not_required"]
    assert [p["attribution"] for p in report_data["pairs"]] == ["caller_declared_verified_exposure"]*3 + ["endpoint_only"]
    assert report_data["pairs"][-1]["deltas"]["input_tokens"] == -30000
    assert report_data["pairs"][-1]["delta_percent"]["input_tokens"] == round(-30000*100/150043, 6)
    for hidden in (digest(9000), digest(9100), digest(9200), "fixture-private"):
        assert hidden not in json.dumps(report_data)

    # Eligibility or missing exposure is not a measured stage intervention.
    sidecar["pairs"][1]["exposure"] = None
    manifest = prepare_fixture(result, sidecar)
    assert manifest["pairs"][1]["exposure"] is None
    report_data = ar.analyze_aggregate_report(manifest)
    assert report_data["pairs"][1]["status"] == "hold_exposure_unknown"
    assert all(v is None for v in report_data["pairs"][1]["deltas"].values())
    assert report_data["pairs"][-1]["status"] == "synthetic_comparable"


def test_prepare_aggregate_v2_refuses_relabelled_or_conflicting_cohort_evidence():
    result, sidecar, bind = source_result_and_cohort_evidence()
    result["runs"][0]["condition"] = "B"
    bind()
    with pytest.raises(ar.ManifestError):
        prepare_fixture(result, sidecar)
    result, sidecar, _ = source_result_and_cohort_evidence()
    sidecar["pairs"][0]["before"]["expected_condition"] = "B"
    with pytest.raises(ar.ManifestError):
        prepare_fixture(result, sidecar)
    result, sidecar, _ = source_result_and_cohort_evidence()
    sidecar["pairs"][0]["cohort"] = {"id": digest(9001), "baseline": "recreated"}
    with pytest.raises(ar.ManifestError):
        prepare_fixture(result, sidecar)
    result, sidecar, _ = source_result_and_cohort_evidence()
    sidecar["pairs"].append(copy.deepcopy(sidecar["pairs"][0]))
    with pytest.raises(ar.ManifestError):
        prepare_fixture(result, sidecar)
    result, sidecar, bind = source_result_and_cohort_evidence()
    sidecar["pairs"] = [sidecar["pairs"][0], sidecar["pairs"][2]]
    for run in result["runs"][2:]:
        run["task_id"] = "different-task"
    bind()
    with pytest.raises(ar.ManifestError):
        prepare_fixture(result, sidecar)

    # The original format remains explicit, not silently upgraded.
    result, sidecar, _ = source_result_and_evidence()
    manifest = prepare_fixture(result, sidecar)
    assert manifest["schema"] == "paired_agent_usage_v1"
    assert all("cohort" not in item and "exposure" not in item for item in manifest["pairs"])
