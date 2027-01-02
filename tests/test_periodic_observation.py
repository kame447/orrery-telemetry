"""Pure #581 observation comparison, using only synthetic task identities."""
from dataclasses import replace

from dashboard.periodic_observation import (
    Baseline, Decision, Identity, Observation, compare_observation,
)

IDENTITY = Identity("fixture-owner", "fixture-task", "fixture-source", "fixture-scope", 1, "g1")
BASELINE = Baseline(IDENTITY, 1, "a" * 64, "normal", 100)
OBSERVATION = Observation(IDENTITY, "a" * 64, "normal", 100)


def compare(**changes):
    args = dict(identity=IDENTITY, identity_verified=True, baseline=BASELINE,
                observation=OBSERVATION, expected_generation=1, now=100, max_age=30)
    return compare_observation(**{**args, **changes})


def test_eight_observations_compare_without_updating_the_baseline():
    baseline = BASELINE
    sequence = (
        ("a", "normal", 0, "unchanged"),
        ("a", "normal", 1, "unchanged"),
        ("b", "normal", 0, "changed"),
        ("b", "normal", 0, "unchanged"),
        ("c", "anomaly", 0, "anomaly"),
        (None, None, 0, "unknown"),
        ("c", "anomaly", 0, "unchanged"),
        ("d", "normal", 0, "changed"),
    )
    valid = eligible = 0
    for index, (fingerprint, kind, delay, expected) in enumerate(sequence, 1):
        now = 100 + index
        observation = (None if fingerprint is None else
                       Observation(IDENTITY, fingerprint * 64, kind, now - delay))
        before = baseline
        decision = compare(baseline=baseline, observation=observation,
                           expected_generation=baseline.state_generation, now=now)
        assert decision.state == expected, index
        assert baseline is before
        valid += observation is not None
        if decision.state in ("changed", "anomaly"):
            eligible += 1
            # Only this fake, already-confirmed completion advances the
            # comparison baseline. The comparator cannot write or start anything.
            baseline = Baseline(IDENTITY, baseline.state_generation + 1,
                                observation.fingerprint, observation.kind, observation.observed_at)
        if index in (6, 7):
            assert baseline == Baseline(IDENTITY, 3, "c" * 64, "anomaly", 105)
    assert (valid, eligible) == (7, 3)
    assert baseline == Baseline(IDENTITY, 4, "d" * 64, "normal", 108)
    assert BASELINE == Baseline(IDENTITY, 1, "a" * 64, "normal", 100)


def test_unverified_and_mismatched_identity_never_becomes_a_change():
    for proof in (False, 1, None, "true"):
        assert compare(identity_verified=proof) == Decision("unknown", "identity_unverified")
    for changes in (
        dict(owner="other-owner"), dict(task="other-task"), dict(source="other-source"),
        dict(scope="other-scope"), dict(source_generation="g2"),
    ):
        other = replace(IDENTITY, **changes)
        assert compare(identity=other) == Decision("unknown", "identity_mismatch")
        assert compare(baseline=replace(BASELINE, identity=other)) == Decision("unknown", "identity_mismatch")
        assert compare(observation=replace(OBSERVATION, identity=other)) == Decision("unknown", "identity_mismatch")
    for malformed in (None, replace(IDENTITY, schema=2), replace(IDENTITY, schema=True),
                      replace(IDENTITY, owner=""), replace(IDENTITY, source="x" * 257),
                      replace(IDENTITY, scope="fixture\nother")):
        assert compare(identity=malformed) == Decision("unknown", "invalid_identity")
    assert compare(observation=replace(OBSERVATION, identity=replace(IDENTITY, schema=2))) == Decision(
        "unknown", "invalid_observation")
    assert compare(baseline=replace(BASELINE, identity=replace(IDENTITY, schema=2))) == Decision(
        "unknown", "invalid_baseline")


def test_missing_malformed_or_racing_state_remains_unknown():
    assert compare(baseline=None) == Decision("unknown", "baseline_missing")
    for invalid in (False, {}, replace(BASELINE, state_generation=0),
                    replace(BASELINE, state_generation=True), replace(BASELINE, state_generation=2**63),
                    replace(BASELINE, fingerprint="missing"), replace(BASELINE, kind="unknown"),
                    replace(BASELINE, confirmed_observed_at=True),
                    replace(BASELINE, confirmed_observed_at=-1),
                    replace(BASELINE, confirmed_observed_at=float("nan")),
                    replace(BASELINE, confirmed_observed_at=float("inf")),
                    replace(BASELINE, confirmed_observed_at=10**1000)):
        assert compare(baseline=invalid) == Decision("unknown", "invalid_baseline")
    for generation in (0, True, 1.0, 2**63):
        assert compare(expected_generation=generation) == Decision("unknown", "invalid_generation")
    assert compare(expected_generation=2) == Decision("unknown", "generation_mismatch")
    assert compare(observation=None) == Decision("unknown", "observation_unavailable")
    for invalid in ({}, replace(OBSERVATION, fingerprint="A" * 64),
                    replace(OBSERVATION, fingerprint="a" * 65),
                    replace(OBSERVATION, kind="unknown"),
                    replace(OBSERVATION, observed_at=True),
                    replace(OBSERVATION, observed_at=float("inf")),
                    replace(OBSERVATION, observed_at=10**1000)):
        assert compare(observation=invalid) == Decision("unknown", "invalid_observation")


def test_freshness_and_clock_checks_are_strict():
    for invalid in (True, -1, float("nan"), float("inf"), 10**1000):
        assert compare(now=invalid) == Decision("unknown", "invalid_clock")
    for invalid in (False, 0, -1, float("nan"), 86401):
        assert compare(max_age=invalid) == Decision("unknown", "invalid_clock")
    assert compare(observation=replace(OBSERVATION, observed_at=101)) == Decision("unknown", "future_observation")
    earlier_baseline = replace(BASELINE, confirmed_observed_at=69)
    assert compare(baseline=earlier_baseline, observation=replace(OBSERVATION, observed_at=69.9)) == Decision(
        "unknown", "stale_observation")
    assert compare(baseline=earlier_baseline, observation=replace(OBSERVATION, observed_at=70)) == Decision(
        "unchanged", "same")
    assert compare() == Decision("unchanged", "same")


def test_older_or_same_timestamp_changed_observation_is_ambiguous():
    for observation in (replace(OBSERVATION, observed_at=99),
                        replace(OBSERVATION, observed_at=99, fingerprint="b" * 64),
                        replace(OBSERVATION, observed_at=99, kind="anomaly")):
        assert compare(now=99, observation=observation) == Decision("unknown", "clock_before_baseline")
        assert compare(observation=observation) == Decision("unknown", "observation_precedes_baseline")
    for observation in (replace(OBSERVATION, fingerprint="b" * 64),
                        replace(OBSERVATION, kind="anomaly")):
        assert compare(observation=observation) == Decision("unknown", "observation_order_unknown")
    assert compare() == Decision("unchanged", "same")
    assert BASELINE.confirmed_observed_at == 100

    confirmed = Baseline(IDENTITY, 3, "c" * 64, "anomaly", 105)
    stale = Observation(IDENTITY, "d" * 64, "normal", 106)
    for observation, reason in ((stale, "stale_observation"), (None, "observation_unavailable"),
                                (stale, "stale_observation"), (None, "observation_unavailable")):
        assert compare(baseline=confirmed, expected_generation=3, observation=observation, now=140) == Decision(
            "unknown", reason)
        assert confirmed == Baseline(IDENTITY, 3, "c" * 64, "anomaly", 105)
    same = Observation(IDENTITY, "c" * 64, "anomaly", 140)
    assert compare(baseline=confirmed, expected_generation=3, observation=same, now=140) == Decision(
        "unchanged", "same")


def test_new_anomaly_is_distinct_from_unchanged_anomaly_or_recovery():
    anomaly = replace(OBSERVATION, kind="anomaly", observed_at=101)
    assert compare(observation=anomaly, now=101) == Decision("anomaly", "verified_anomaly")
    known_anomaly = replace(BASELINE, kind="anomaly")
    assert compare(baseline=known_anomaly, observation=anomaly, now=101) == Decision("unchanged", "same")
    assert compare(baseline=known_anomaly, observation=replace(OBSERVATION, observed_at=101), now=101) == Decision(
        "changed", "verified_change")
    assert compare(observation=replace(OBSERVATION, fingerprint="b" * 64, observed_at=101), now=101) == Decision(
        "changed", "verified_change")
