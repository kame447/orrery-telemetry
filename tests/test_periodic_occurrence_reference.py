"""Test-only occurrence reference; no runtime caller or dispatch authority."""
from dataclasses import FrozenInstanceError, dataclass, replace

from dashboard.periodic_observation import (
    Baseline, Identity, Observation, _identifier, _identity, _semantic, _time,
)
from dashboard.periodic_transition import StateRecord, plan_observation


@dataclass(frozen=True)
class OccurrenceReceipt:
    store_incarnation: str
    event_key: str
    observation: Observation


@dataclass(frozen=True)
class ReceiptResult:
    state: str
    reason: str
    receipt: OccurrenceReceipt | None = None


def _observation(value):
    return (type(value) is Observation and _identity(value.identity)
            and _semantic(value.fingerprint, value.kind) and _time(value.observed_at))


def _receipt(value):
    return (type(value) is OccurrenceReceipt and _identifier(value.store_incarnation)
            and _identifier(value.event_key) and _observation(value.observation))


def _same_observation(left, right):
    if (left.identity != right.identity or left.fingerprint != right.fingerprint
            or left.kind != right.kind or type(left.observed_at) is not type(right.observed_at)):
        return False
    if type(left.observed_at) is float:
        return left.observed_at.hex() == right.observed_at.hex()
    return left.observed_at == right.observed_at


def bind_occurrence(*, identity, identity_verified, observation_order_verified,
                    observation, event_key, now, max_age, store_incarnation,
                    index_verified, capacity_available, prior):
    """Propose an inert receipt or reference an exact prior one. Never dispatch.

    The caller must verify the source, ordering and complete index read in the
    same store incarnation. A missing prior is not proof of absence after loss.
    A hold preserves all existing receipts; capacity/expiry never imply reuse.
    """
    if identity_verified is not True:
        return ReceiptResult("hold", "identity_unverified")
    if not _identity(identity):
        return ReceiptResult("hold", "invalid_identity")
    if observation_order_verified is not True:
        return ReceiptResult("hold", "observation_order_unverified")
    if index_verified is not True or not _identifier(store_incarnation):
        return ReceiptResult("hold", "index_unverified")
    if not _identifier(event_key) or not _observation(observation):
        return ReceiptResult("hold", "invalid_occurrence")
    if observation.identity != identity:
        return ReceiptResult("hold", "identity_mismatch")
    if not _time(now) or not _time(max_age) or not 0 < max_age <= 86400:
        return ReceiptResult("hold", "invalid_clock")
    if prior is not None:
        if not _receipt(prior) or prior.store_incarnation != store_incarnation:
            return ReceiptResult("hold", "receipt_incarnation_or_shape_conflict")
        old_identity = prior.observation.identity
        if (prior.event_key != event_key
                or (old_identity.owner, old_identity.task) != (identity.owner, identity.task)):
            return ReceiptResult("hold", "receipt_lookup_conflict")
        if not _same_observation(prior.observation, observation):
            return ReceiptResult("hold", "event_key_conflict")
    if observation.observed_at > now:
        return ReceiptResult("hold", "future_observation")
    if now - observation.observed_at > max_age:
        return ReceiptResult("hold", "stale_observation")
    if prior is not None:
        return ReceiptResult("existing", "same_occurrence", prior)
    if capacity_available is not True:
        return ReceiptResult("hold", "receipt_capacity_unknown")
    return ReceiptResult("propose", "new_occurrence",
                         OccurrenceReceipt(store_incarnation, event_key, observation))


I = Identity("fixture-owner", "fixture-task", "fixture-source", "fixture-scope", 1, "fixture-source-1")
SAME = Observation(I, "a" * 64, "normal", 101)
CHANGED = Observation(I, "d" * 64, "normal", 102)
ANOMALY = Observation(I, "a" * 64, "anomaly", 102)
S0 = StateRecord(Baseline(I, 7, "a" * 64, "normal", 100), "b" * 64, "c" * 64)


def bind(**changes):
    args = dict(
        identity=I, identity_verified=True, observation_order_verified=True,
        observation=SAME, event_key="fixture-event", now=103, max_age=3,
        store_incarnation="fixture-store-1", index_verified=True,
        capacity_available=True, prior=None)
    return bind_occurrence(**{**args, **changes})


def test_occurrence_reference_binds_the_exact_verified_tuple():
    first = bind()
    assert first.state == "propose" and first.receipt.observation is SAME
    receipt = first.receipt
    cases = [
        ("new", {}, "propose", "new_occurrence"),
        ("repeat", dict(prior=receipt), "existing", "same_occurrence"),
        ("repeat-copy", dict(prior=receipt, observation=replace(SAME)), "existing", "same_occurrence"),
        ("repeat-full", dict(prior=receipt, capacity_available=False), "existing", "same_occurrence"),
        ("content", dict(prior=receipt, observation=CHANGED), "hold", "event_key_conflict"),
        ("kind", dict(prior=receipt, observation=ANOMALY), "hold", "event_key_conflict"),
        ("newer-time", dict(prior=receipt, observation=replace(SAME, observed_at=102)), "hold", "event_key_conflict"),
        ("time-type", dict(prior=receipt, observation=replace(SAME, observed_at=101.0)), "hold", "event_key_conflict"),
        ("lookup-key", dict(prior=receipt, event_key="fixture-other"), "hold", "receipt_lookup_conflict"),
        ("store", dict(prior=receipt, store_incarnation="fixture-other"), "hold", "receipt_incarnation_or_shape_conflict"),
        ("prior-shape", dict(prior=object()), "hold", "receipt_incarnation_or_shape_conflict"),
        ("prior-invalid-time", dict(prior=replace(receipt, observation=replace(SAME, observed_at=True))),
         "hold", "receipt_incarnation_or_shape_conflict"),
        ("identity-unverified", dict(identity_verified=1), "hold", "identity_unverified"),
        ("identity-malformed", dict(identity=replace(I, schema=True)), "hold", "invalid_identity"),
        ("order-unverified", dict(observation_order_verified=1), "hold", "observation_order_unverified"),
        ("index-unverified", dict(index_verified=False), "hold", "index_unverified"),
        ("index-bool", dict(index_verified=1), "hold", "index_unverified"),
        ("store-empty", dict(store_incarnation=""), "hold", "index_unverified"),
        ("event-empty", dict(event_key=""), "hold", "invalid_occurrence"),
        ("event-space", dict(event_key=" fixture"), "hold", "invalid_occurrence"),
        ("missing-obs", dict(observation=None), "hold", "invalid_occurrence"),
        ("bad-fingerprint", dict(observation=replace(SAME, fingerprint="A" * 64)), "hold", "invalid_occurrence"),
        ("bad-kind", dict(observation=replace(SAME, kind="other")), "hold", "invalid_occurrence"),
        ("bool-time", dict(observation=replace(SAME, observed_at=True)), "hold", "invalid_occurrence"),
        ("infinite-time", dict(observation=replace(SAME, observed_at=float("inf"))), "hold", "invalid_occurrence"),
        ("identity-mismatch", dict(observation=replace(SAME, identity=replace(I, source="fixture-other"))),
         "hold", "identity_mismatch"),
        ("clock-bool", dict(now=True), "hold", "invalid_clock"),
        ("clock-cap", dict(max_age=86401), "hold", "invalid_clock"),
        ("clock-zero", dict(max_age=0), "hold", "invalid_clock"),
        ("clock-nan", dict(max_age=float("nan")), "hold", "invalid_clock"),
        ("future", dict(now=100), "hold", "future_observation"),
        ("stale", dict(now=105), "hold", "stale_observation"),
        ("inclusive", dict(now=104), "propose", "new_occurrence"),
        ("existing-stale", dict(prior=receipt, now=105), "hold", "stale_observation"),
        ("no-capacity", dict(capacity_available=False), "hold", "receipt_capacity_unknown"),
        ("cap-bool", dict(capacity_available=1), "hold", "receipt_capacity_unknown"),
        ("unobserved-reopen", dict(prior=None, index_verified=False, store_incarnation="fixture-store-2"),
         "hold", "index_unverified"),
    ]
    for field in ("source", "scope", "source_generation", "owner", "task"):
        identity = replace(I, **{field: "fixture-alternate"})
        reason = "receipt_lookup_conflict" if field in ("owner", "task") else "event_key_conflict"
        cases.append(("identity-" + field,
                      dict(identity=identity, observation=replace(SAME, identity=identity), prior=receipt),
                      "hold", reason))
    for field in ("owner", "task"):
        identity = replace(I, **{field: "fixture-alternate"})
        cases.append(("separate-" + field,
                      dict(identity=identity, observation=replace(SAME, identity=identity), prior=None),
                      "propose", "new_occurrence"))
    zero = replace(SAME, observed_at=-0.0)
    zero_receipt = bind(observation=zero, now=0, max_age=1).receipt
    assert zero_receipt is not None
    cases.append(("negative-zero-alias",
                  dict(observation=replace(zero, observed_at=0.0), now=0, max_age=1, prior=zero_receipt),
                  "hold", "event_key_conflict"))

    assert len(cases) == 45
    for name, changes, state, reason in cases:
        one, two = bind(**changes), bind(**changes)
        assert (one.state, one.reason) == (state, reason), (name, one)
        assert one == two, (name, one, two)
        if state == "hold":
            assert one.receipt is None
        elif state == "existing":
            assert one.receipt is receipt
        else:
            assert type(one.receipt) is OccurrenceReceipt
    assert receipt.observation is SAME and receipt.event_key == "fixture-event"


def test_reference_receipt_is_frozen():
    receipt = bind().receipt
    try:
        receipt.event_key = "changed"
        raise AssertionError("receipt is not frozen")
    except FrozenInstanceError:
        pass
    assert receipt.observation is SAME and receipt.event_key == "fixture-event"


def test_reference_binds_verified_no_change_or_plan_hold_separately():
    def plan(observation, *, current=S0):
        return plan_observation(
            identity=I, identity_verified=True, observation_order_verified=True,
            expected=S0, current=current, observation=observation,
            event_key="fixture-event", active=None, now=103, max_age=3)

    assert plan(SAME).state == "no_change"
    receipt = bind().receipt
    assert receipt is not None
    # The disconnected planner does not know about ingress receipts.
    assert plan(CHANGED).state == "propose"
    assert bind(observation=CHANGED, prior=receipt).reason == "event_key_conflict"
    assert plan(CHANGED, current=replace(S0, state_digest="f" * 64)).reason == "state_conflict"
    held = bind(observation=CHANGED).receipt
    assert held is not None
    assert bind(observation=ANOMALY, prior=held).reason == "event_key_conflict"
    assert bind(observation=CHANGED, prior=held).state == "existing"


def test_reference_independent_absent_snapshots_are_not_an_atomic_claim():
    # Two callers supplied independent absent snapshots.
    one, two = bind(), bind(observation=CHANGED)
    assert one.state == two.state == "propose"
    assert one.receipt != two.receipt
