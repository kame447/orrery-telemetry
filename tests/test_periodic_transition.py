"""Synthetic #581 state-transition proposals: no store, action or service."""
from dataclasses import replace

from dashboard.periodic_observation import Baseline, Decision, Identity, Observation
from dashboard.periodic_transition import (
    Completion, Plan, PlanResult, StateRecord, Transition,
    plan_observation, propose_transition,
)

I = Identity("fixture-owner", "fixture-task", "fixture-source", "fixture-scope", 1, "g1")
S0 = StateRecord(Baseline(I, 7, "a" * 64, "normal", 100), "1" * 64, "2" * 64)
O1 = Observation(I, "b" * 64, "normal", 101)
O2 = Observation(I, "c" * 64, "anomaly", 102)
K1, K2 = "fixture-event-1", "fixture-event-2"
P1 = Plan(S0, O1, K1)
R1 = Completion(P1, "fixture-run-1", "3" * 64, "completed", 102)
S1 = StateRecord(Baseline(I, 8, "b" * 64, "normal", 101),
                 "1" * 64, "3" * 64, K1, "fixture-run-1")


def plan(**changes):
    args = dict(identity=I, identity_verified=True, observation_order_verified=True,
                expected=S0, current=S0, observation=O1, event_key=K1,
                active=None, now=103, max_age=30)
    return plan_observation(**{**args, **changes})


def transition(**changes):
    args = dict(identity=I, identity_verified=True, observation_order_verified=True,
                expected=S0, current=S0, observation=O1, active=P1,
                expected_run_id=R1.run_id, candidate_state_digest=R1.candidate_state_digest,
                completion=R1, completion_verified=True, now=103, max_age=30)
    return propose_transition(**{**args, **changes})


def test_unchanged_observation_does_not_propose_a_plan():
    same = Observation(I, "a" * 64, "normal", 101)
    assert plan(observation=same) == PlanResult("no_change", "same")
    assert S0.baseline.state_generation == 7


def test_verified_change_and_anomaly_propose_distinct_plans_only():
    assert plan() == PlanResult("propose", "verified_change", P1)
    assert plan(observation=O2, event_key=K2) == PlanResult(
        "propose", "verified_anomaly", Plan(S0, O2, K2))
    assert S0.baseline.confirmed_observed_at == 100


def test_repeating_same_key_and_tuple_references_existing_plan():
    result = plan(active=P1)
    assert result == PlanResult("existing", "same_plan", P1)
    assert result.plan is P1
    recovered = replace(P1)
    assert plan(active=recovered).plan is recovered


def test_while_active_same_key_different_tuple_and_other_keys_hold():
    assert plan(active=P1, observation=O2) == PlanResult("hold", "event_key_conflict")
    assert plan(active=P1, event_key=K2) == PlanResult("hold", "active_plan")
    assert P1 == Plan(S0, O1, K1)


def test_detached_plan_or_decision_cannot_replace_recomputed_comparison():
    same = Observation(I, "a" * 64, "normal", 101)
    forged_plan = Plan(S0, same, K1)
    forged_receipt = replace(R1, plan=forged_plan)
    assert plan(observation=same, active=forged_plan) == PlanResult("hold", "comparison_no_change")
    assert transition(observation=same, active=forged_plan, completion=forged_receipt) == Transition(
        "hold", "comparison_no_change")
    assert plan(active=PlanResult("propose", "verified_change", P1)) == PlanResult("hold", "invalid_active")
    assert transition(active=Decision("changed", "verified_change")) == Transition("hold", "invalid_active")


def test_generation_and_entire_record_must_match_the_prior_read():
    for newer in (
        replace(S0, baseline=replace(S0.baseline, state_generation=8)),
        replace(S0, baseline=replace(S0.baseline, fingerprint="d" * 64)),
        replace(S0, baseline=replace(S0.baseline, confirmed_observed_at=99)),
        replace(S0, instructions_digest="4" * 64),
        replace(S0, state_digest="4" * 64),
        replace(S0, baseline=replace(S0.baseline, identity=replace(I, owner="other-owner"))),
    ):
        assert plan(current=newer) == PlanResult("hold", "state_conflict")
        assert transition(current=newer) == Transition("hold", "state_conflict")
    assert plan(active=replace(P1, previous=replace(S0, state_digest="4" * 64))) == PlanResult(
        "hold", "active_state_conflict")


def test_exact_confirmed_completion_proposes_next_generation_without_writing():
    assert transition() == Transition("propose", "verified_change", S1)
    assert (S0.baseline.state_generation, S0.baseline.confirmed_observed_at) == (7, 100)
    assert R1.plan is P1 and P1.previous is S0
    anomalous = Plan(S0, O2, K2)
    receipt = Completion(anomalous, "fixture-run-2", S0.state_digest, "completed", 103)
    result = transition(observation=O2, active=anomalous, expected_run_id=receipt.run_id,
                        candidate_state_digest=S0.state_digest, completion=receipt)
    assert result == Transition("propose", "verified_anomaly",
                                StateRecord(Baseline(I, 8, "c" * 64, "anomaly", 102),
                                            S0.instructions_digest, S0.state_digest, K2, receipt.run_id))


def test_repeated_exact_receipt_is_same_proposal_and_stale_receipt_cannot_advance():
    first = transition()
    assert first == transition()
    # Simulate, but do not implement, a successful external atomic commit.
    assert transition(current=first.proposed) == Transition("hold", "state_conflict")
    assert transition(expected=first.proposed, current=first.proposed) == Transition(
        "hold", "comparison_no_change")
    assert first.proposed == S1


def test_completion_must_bind_exact_plan_run_state_and_observation():
    for other in (
        replace(P1, event_key=K2),
        replace(P1, previous=replace(S0, instructions_digest="4" * 64)),
        replace(P1, previous=replace(S0, state_digest="4" * 64)),
        replace(P1, previous=replace(S0, baseline=replace(S0.baseline, state_generation=8))),
        replace(P1, previous=replace(S0, baseline=replace(S0.baseline, identity=replace(I, owner="other")))),
        replace(P1, observation=replace(O1, identity=replace(I, source_generation="g2"))),
        replace(P1, observation=replace(O1, fingerprint="d" * 64)),
        replace(P1, observation=replace(O1, kind="anomaly")),
        replace(P1, observation=replace(O1, observed_at=102)),
    ):
        assert transition(completion=replace(R1, plan=other)) == Transition("hold", "completion_binding_mismatch")
    assert transition(completion=replace(R1, run_id="other-run")) == Transition(
        "hold", "completion_binding_mismatch")
    assert transition(candidate_state_digest="4" * 64) == Transition("hold", "completion_binding_mismatch")
    assert transition(active=replace(P1, observation=O2)) == Transition("hold", "active_binding_mismatch")
    for time in (100, 104):
        assert transition(completion=replace(R1, completed_at=time)) == Transition("hold", "completion_time_mismatch")


def test_missing_or_unverified_completion_never_releases_the_existing_plan():
    assert transition(completion=None) == Transition("hold", "completion_unavailable")
    for proof in (False, None, 1, "true"):
        assert transition(completion_verified=proof) == Transition("hold", "completion_unverified")
    for _ in range(2):
        assert transition(completion=replace(R1, outcome="unknown")) == Transition(
            "hold", "completion_not_confirmed")
        assert plan(active=P1) == PlanResult("existing", "same_plan", P1)
    assert P1.previous == S0


def test_rejection_cancellation_or_failure_does_not_propose_a_new_baseline():
    for outcome in ("rejected", "cancelled", "failed", "accepted"):
        assert transition(completion=replace(R1, outcome=outcome)) == Transition(
            "hold", "completion_not_confirmed")
    assert S0.baseline == Baseline(I, 7, "a" * 64, "normal", 100)


def test_unknown_and_ambiguous_observations_remain_hold_even_with_a_receipt():
    cases = (
        (dict(observation=None), "observation_unavailable"),
        (dict(observation=replace(O1, observed_at=99)), "observation_precedes_baseline"),
        (dict(observation=replace(O1, observed_at=100)), "observation_order_unknown"),
        (dict(observation=replace(O1, observed_at=104)), "future_observation"),
        (dict(now=132), "stale_observation"),
        (dict(now=99, observation=replace(O1, observed_at=99)), "clock_before_baseline"),
        (dict(observation=replace(O1, identity=replace(I, source_generation="g2"))), "identity_mismatch"),
    )
    for kwargs, reason in cases:
        assert plan(**kwargs) == PlanResult("hold", reason)
        assert transition(**kwargs) == Transition("hold", reason)


def test_malformed_or_unverified_inputs_do_not_create_a_proposal():
    for proof in (False, 1, None):
        assert plan(identity_verified=proof) == PlanResult("hold", "identity_unverified")
        assert transition(observation_order_verified=proof) == Transition("hold", "observation_order_unverified")
    for bad in (None, {}, replace(S0, baseline=None), replace(S0, instructions_digest="invalid"),
                replace(S0, state_digest="invalid"), replace(S0, last_event_key=K1)):
        assert plan(expected=bad) == PlanResult("hold", "invalid_expected")
        assert transition(current=bad) == Transition("hold", "invalid_current")
    assert plan(event_key="") == PlanResult("hold", "invalid_event_key")
    assert transition(active=None) == Transition("hold", "invalid_active")
    assert transition(expected_run_id="") == Transition("hold", "invalid_candidate")
    assert transition(candidate_state_digest="invalid") == Transition("hold", "invalid_candidate")
    assert transition(completion=replace(R1, completed_at=True)) == Transition("hold", "invalid_completion")


def test_exhausted_generation_or_previously_completed_key_or_run_holds():
    max_state = replace(S0, baseline=replace(S0.baseline, state_generation=2**63 - 1))
    pending = Plan(max_state, O1, K1)
    assert plan(expected=max_state, current=max_state) == PlanResult("hold", "generation_exhausted")
    assert transition(expected=max_state, current=max_state, active=pending,
                      completion=replace(R1, plan=pending)) == Transition("hold", "generation_exhausted")
    for event_key, run_id in ((K1, R1.run_id), (K1, "other-run"), (K2, R1.run_id)):
        repeated = replace(S0, last_event_key=event_key, last_run_id=run_id)
        pending = Plan(repeated, O1, K1)
        if event_key == K1:
            assert plan(expected=repeated, current=repeated) == PlanResult("hold", "duplicate_event")
        assert transition(expected=repeated, current=repeated, active=pending,
                          completion=replace(R1, plan=pending)) == Transition("hold", "duplicate_completion")


def test_long_running_receipt_cannot_refresh_a_stale_observation_or_replan():
    receipt = replace(R1, completed_at=131)
    # At exactly max_age the verified observation is still current.
    assert transition(completion=receipt, now=131) == Transition("propose", "verified_change", S1)
    # A confirmed receipt's later time is not a fresh observation. Keep the
    # original plan and record; another check must not propose a retry.
    for _ in range(2):
        assert transition(completion=receipt, now=132) == Transition("hold", "stale_observation")
        assert plan(active=P1, now=132) == PlanResult("hold", "stale_observation")
    assert P1.previous == S0 and P1.observation == O1


def test_two_pure_proposals_are_not_an_atomic_compare_and_swap():
    one = plan()
    two = plan(observation=O2, event_key=K2)
    assert one.state == two.state == "propose"  # Same initial read, no claim.
    other_receipt = Completion(two.plan, "fixture-run-2", "4" * 64, "completed", 103)
    second = transition(observation=O2, active=two.plan, expected_run_id=other_receipt.run_id,
                        candidate_state_digest=other_receipt.candidate_state_digest,
                        completion=other_receipt)
    first = transition()
    assert first.state == second.state == "propose"
    assert first.proposed.baseline.state_generation == second.proposed.baseline.state_generation == 8
    # An external CAS, represented here only by replacing the current value,
    # would make the other prior read stale; this function does no atomic write.
    assert transition(current=first.proposed, observation=O2, active=two.plan,
                      expected_run_id=other_receipt.run_id,
                      candidate_state_digest=other_receipt.candidate_state_digest,
                      completion=other_receipt) == Transition("hold", "state_conflict")
    assert S0.baseline.state_generation == 7
