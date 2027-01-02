"""Pure periodic task planning and confirmed-state transition proposals.

The caller must verify identity, observation ordering, completion provenance,
and the digests of the actual state and instruction bytes. A proposal is not
a durable claim, permission, or proof that any state was written. Concurrent
writers still require an atomic compare-and-swap in the future storage layer.
"""
from dataclasses import dataclass
import re

from .periodic_observation import (
    Baseline, Decision, Observation, _generation, _identifier, _identity,
    _semantic, _time, compare_observation,
)


@dataclass(frozen=True)
class StateRecord:
    baseline: Baseline
    instructions_digest: str
    state_digest: str
    last_event_key: str | None = None
    last_run_id: str | None = None


@dataclass(frozen=True)
class Plan:
    previous: StateRecord
    observation: Observation
    event_key: str


@dataclass(frozen=True)
class PlanResult:
    state: str
    reason: str
    plan: Plan | None = None


@dataclass(frozen=True)
class Completion:
    plan: Plan
    run_id: str
    candidate_state_digest: str
    outcome: str
    completed_at: float


@dataclass(frozen=True)
class Transition:
    state: str
    reason: str
    proposed: StateRecord | None = None


def _digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _baseline(value):
    return (type(value) is Baseline and _identity(value.identity)
            and _generation(value.state_generation)
            and _semantic(value.fingerprint, value.kind)
            and _time(value.confirmed_observed_at))


def _record(value):
    return (type(value) is StateRecord and _baseline(value.baseline)
            and _digest(value.instructions_digest) and _digest(value.state_digest)
            and ((value.last_event_key is None and value.last_run_id is None)
                 or (_identifier(value.last_event_key) and _identifier(value.last_run_id))))


def _observation(value):
    return (type(value) is Observation and _identity(value.identity)
            and _semantic(value.fingerprint, value.kind) and _time(value.observed_at))


def _plan(value):
    return (type(value) is Plan and _record(value.previous)
            and _observation(value.observation) and _identifier(value.event_key))


def _completion(value):
    return (type(value) is Completion and _plan(value.plan)
            and _identifier(value.run_id) and _digest(value.candidate_state_digest)
            and _identifier(value.outcome) and _time(value.completed_at))


def _compare(*, identity, identity_verified, observation_order_verified, expected,
             current, observation, now, max_age):
    if identity_verified is not True:
        return Decision("unknown", "identity_unverified")
    if observation_order_verified is not True:
        return Decision("unknown", "observation_order_unverified")
    if not _record(expected):
        return Decision("unknown", "invalid_expected")
    if not _record(current):
        return Decision("unknown", "invalid_current")
    if expected != current:
        return Decision("unknown", "state_conflict")
    return compare_observation(
        identity=identity, identity_verified=identity_verified, baseline=current.baseline,
        observation=observation, expected_generation=expected.baseline.state_generation,
        now=now, max_age=max_age)


def plan_observation(*, identity, identity_verified, observation_order_verified,
                     expected, current, observation, event_key, active, now, max_age):
    """Compare the current observation, without reserving or launching a task.

    active is the independently read existing plan, not a claim made here.
    A hold never asks the caller to release or replace that plan. Repeated
    identical requests may reference it but do not propose another one.
    """
    decision = _compare(
        identity=identity, identity_verified=identity_verified,
        observation_order_verified=observation_order_verified, expected=expected,
        current=current, observation=observation, now=now, max_age=max_age)
    if decision.state == "unknown":
        return PlanResult("hold", decision.reason)
    if active is not None:
        if not _plan(active):
            return PlanResult("hold", "invalid_active")
        if active.previous != current:
            return PlanResult("hold", "active_state_conflict")
        if not _identifier(event_key):
            return PlanResult("hold", "invalid_event_key")
        if active.event_key != event_key:
            return PlanResult("hold", "active_plan")
        if active.observation != observation:
            return PlanResult("hold", "event_key_conflict")
        if decision.state not in ("changed", "anomaly"):
            return PlanResult("hold", "comparison_no_change")
        return PlanResult("existing", "same_plan", active)
    if decision.state == "unchanged":
        return PlanResult("no_change", decision.reason)
    if decision.state not in ("changed", "anomaly"):
        return PlanResult("hold", "comparison_unknown")
    if not _identifier(event_key):
        return PlanResult("hold", "invalid_event_key")
    if current.last_event_key == event_key:
        return PlanResult("hold", "duplicate_event")
    if not _generation(current.baseline.state_generation + 1):
        return PlanResult("hold", "generation_exhausted")
    return PlanResult("propose", decision.reason, Plan(current, observation, event_key))


def propose_transition(*, identity, identity_verified, observation_order_verified,
                       expected, current, observation, active, expected_run_id,
                       candidate_state_digest, completion, completion_verified,
                       now, max_age):
    """Return a hold or an immutable proposed next record, never a saved state.

    The expected record is a prior read; the current record is independently
    supplied by the caller. Recompute the observation decision rather than
    trusting a previously returned Decision or PlanResult. Unknown or refused
    completion cannot advance the baseline or clear an active plan.
    """
    decision = _compare(
        identity=identity, identity_verified=identity_verified,
        observation_order_verified=observation_order_verified, expected=expected,
        current=current, observation=observation, now=now, max_age=max_age)
    if decision.state == "unknown":
        return Transition("hold", decision.reason)
    if decision.state == "unchanged":
        return Transition("hold", "comparison_no_change")
    if decision.state not in ("changed", "anomaly"):
        return Transition("hold", "comparison_unknown")
    if not _plan(active):
        return Transition("hold", "invalid_active")
    if active.previous != current or active.observation != observation:
        return Transition("hold", "active_binding_mismatch")
    if completion is None:
        return Transition("hold", "completion_unavailable")
    if completion_verified is not True:
        return Transition("hold", "completion_unverified")
    if not _identifier(expected_run_id) or not _digest(candidate_state_digest):
        return Transition("hold", "invalid_candidate")
    if not _completion(completion):
        return Transition("hold", "invalid_completion")
    if completion.outcome != "completed":
        return Transition("hold", "completion_not_confirmed")
    if (completion.plan != active or completion.run_id != expected_run_id
            or completion.candidate_state_digest != candidate_state_digest):
        return Transition("hold", "completion_binding_mismatch")
    if not observation.observed_at <= completion.completed_at <= now:
        return Transition("hold", "completion_time_mismatch")
    if current.last_event_key == active.event_key or current.last_run_id == expected_run_id:
        return Transition("hold", "duplicate_completion")
    generation = current.baseline.state_generation + 1
    if not _generation(generation):
        return Transition("hold", "generation_exhausted")

    next_record = StateRecord(
        Baseline(current.baseline.identity, generation, observation.fingerprint,
                 observation.kind, observation.observed_at),
        current.instructions_digest, candidate_state_digest, active.event_key, expected_run_id)
    return Transition("propose", decision.reason, next_record)
