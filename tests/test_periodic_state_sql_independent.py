"""Independent synthetic shared-memory state oracles; never actual files or service."""
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import uuid

from dashboard.periodic_observation import Baseline, Identity, Observation
from dashboard.periodic_transition import Completion, StateRecord
from dashboard.periodic_state_sql import MemoryState

I = Identity("fixture-owner", "fixture-task", "fixture-source", "fixture-scope", 1, "g1")
INSTRUCTIONS = b"fixture instructions"
ZERO = b"fixture zero"
H = lambda b: hashlib.sha256(b).hexdigest()
S0 = StateRecord(Baseline(I, 7, "a" * 64, "normal", 100), H(INSTRUCTIONS), H(ZERO))
O1 = Observation(I, "b" * 64, "normal", 101)
O2 = Observation(I, "c" * 64, "anomaly", 103)
O3 = Observation(I, "d" * 64, "normal", 105)
K1, K2, K3 = "fixture-event-1", "fixture-event-2", "fixture-event-3"
R1, R2 = "fixture-run-1", "fixture-run-2"


@contextmanager
def duo():
    name = uuid.uuid4().hex
    a = MemoryState(name, store_incarnation="fixture-store")
    b = MemoryState(name, store_incarnation="fixture-store")
    try:
        assert a.initialize().state == "initialized"
        assert a.bootstrap(identity=I, identity_verified=True, record=S0,
                           instructions=INSTRUCTIONS, state=ZERO).state == "bootstrapped"
        assert read(b).record == S0
        yield a, b
    finally:
        b.close()
        a.close()


def read(store):
    return store.read(identity=I, identity_verified=True)


def plan(store, expected=S0, observation=O1, event_key=K1, now=102):
    return store.record_plan(identity=I, identity_verified=True,
        observation_order_verified=True, expected=expected, observation=observation,
        event_key=event_key, now=now, max_age=30)


def complete(store, expected, active, run_id, body, now=None, completed_at=None,
             outcome="completed", completion_verified=True):
    observation = active.observation
    completed_at = observation.observed_at + 1 if completed_at is None else completed_at
    now = completed_at if now is None else now
    receipt = Completion(active, run_id, H(body), outcome, completed_at)
    return store.apply_completion(identity=I, identity_verified=True,
        observation_order_verified=True, expected=expected, observation=observation,
        event_key=active.event_key, expected_run_id=run_id,
        candidate_state=body, completion=receipt, completion_verified=completion_verified,
        now=now, max_age=30)


def snapshot(store):
    # Test-only, wholly synthetic rows; no output of raw bytes.
    db = store._db
    names = [r[0] for r in db.execute(
        "SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return tuple((name, tuple(sorted(
        (tuple(row) for row in db.execute('SELECT * FROM main."' + name.replace('"', '""') + '"')),
        key=repr))) for name in names)


def current(store, expected, active):
    value = read(store)
    assert value.state == "current"
    assert value.record == expected and value.active == active


def test_unchanged_and_unknown_observations_do_not_record_a_plan():
    with duo() as (a, b):
        before = snapshot(a)
        changes = (a._db.total_changes, b._db.total_changes)
        same = Observation(I, S0.baseline.fingerprint, S0.baseline.kind, 101)

        def check(result, state, reason):
            assert (result.state, result.reason) == (state, reason)
            assert result.record is None and result.active is None
            assert snapshot(a) == snapshot(b) == before
            assert (a._db.total_changes, b._db.total_changes) == changes
            current(a, S0, None)
            current(b, S0, None)

        # A repeated delivery and a new, equivalent observation are both no-ops.
        check(plan(a, observation=same), "no_change", "same")
        check(plan(b, observation=same), "no_change", "same")
        check(plan(b, observation=replace(same, observed_at=102), event_key=K2, now=103),
              "no_change", "same")

        # Unknown evidence is not an observed unchanged state or permission.
        for observation, now, reason in (
            (None, 102, "observation_unavailable"),
            (replace(same, observed_at=99), 102, "observation_precedes_baseline"),
            (replace(O1, observed_at=100), 102, "observation_order_unknown"),
            (replace(O1, observed_at=104), 103, "future_observation"),
            (O1, 132, "stale_observation"),
        ):
            check(plan(a, observation=observation, event_key=K2, now=now), "hold", reason)
        for proof, reason in (("identity_verified", "identity_unverified"),
                              ("observation_order_verified", "observation_order_unverified")):
            kwargs = dict(identity=I, identity_verified=True, observation_order_verified=True,
                          expected=S0, observation=same, event_key=K2, now=102, max_age=30)
            kwargs[proof] = False
            check(b.record_plan(**kwargs), "hold", reason)

        # A later, distinct verified occurrence with changed content is eligible.
        changed = replace(O1, observed_at=103)
        result = plan(b, observation=changed, event_key=K3, now=104)
        assert (result.state, result.reason) == ("planned", "verified_change")
        assert result.record == S0
        assert result.active.previous == S0 and result.active.observation == changed
        assert result.active.event_key == K3
        current(a, S0, result.active)
        current(b, S0, result.active)
        assert a._db.execute("SELECT event_key,status,run_id,receipt,applied_record "
                             "FROM main.periodic_events").fetchall() == [(K3, "planned", None, None, None)]
        assert snapshot(a) == snapshot(b)


def test_two_connections_single_active_and_stale_generation():
    with duo() as (a, b):
        old_a, old_b = read(a).record, read(b).record
        assert old_a == old_b == S0
        assert plan(a, old_a).state == "planned"
        active = read(b).active
        assert active is not None
        held = snapshot(a)
        assert plan(b, old_b).state == "existing"
        assert plan(b, old_b, O2, K1, 104).state == "hold"
        assert plan(b, old_b, O2, K2, 104).state == "hold"
        assert snapshot(a) == snapshot(b) == held
        current(a, S0, active)
        assert complete(a, old_a, active, R1, b"fixture one").state == "applied"
        fresh = read(b).record
        assert fresh.baseline.state_generation == 8
        assert fresh.baseline.fingerprint == O1.fingerprint
        assert fresh.state_digest == H(b"fixture one")
        assert read(b).active is None
        after = snapshot(b)
        assert plan(b, old_b, O2, K2, 104).state == "hold"
        assert snapshot(a) == snapshot(b) == after


def test_distinct_old_event_and_run_keys_are_never_reused():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        p1 = read(a).active
        assert complete(a, S0, p1, R1, b"fixture one").state == "applied"
        s1 = read(b).record
        assert plan(b, s1, O2, K2, 104).state == "planned"
        p2 = read(a).active
        assert complete(b, s1, p2, R2, b"fixture two").state == "applied"
        s2 = read(a).record
        assert s2.baseline.state_generation == 9
        assert (s2.last_event_key, s2.last_run_id) == (K2, R2)
        assert s2.state_digest == H(b"fixture two")
        # O3 is fresh and changed, thus cannot fail merely for old timestamp/unchanged.
        before = snapshot(b)
        assert plan(a, s2, O3, K1, 106).state == "hold"
        assert snapshot(a) == snapshot(b) == before
        assert plan(a, s2, O3, K3, 106).state == "planned"
        p3 = read(b).active
        held = snapshot(a)
        assert complete(b, s2, p3, R1, b"fixture three", now=106).state == "hold"
        current(a, s2, p3)
        current(b, s2, p3)
        assert snapshot(a) == snapshot(b) == held


def test_locked_writer_and_nested_transaction_do_not_modify_anything():
    with duo() as (a, b):
        before = snapshot(a)
        a._db.execute("BEGIN IMMEDIATE")
        try:
            locked = plan(b)
            assert (locked.state, locked.reason) == ("hold", "store_busy")
            assert not b._db.in_transaction
            assert a._db.in_transaction
        finally:
            a._db.execute("ROLLBACK")
        assert snapshot(a) == snapshot(b) == before
        # Existing work belongs to the caller, never to the store wrapper.
        # Run without a TEMP schema first so an attachment guard cannot mask a
        # broken nested-transaction rollback.
        a._db.execute("SAVEPOINT fixture_caller")
        try:
            for operation in (a.initialize, lambda: read(a), lambda: plan(a)):
                result = operation()
                assert (result.state, result.reason) == ("hold", "transaction_in_progress")
                assert a._db.in_transaction
            a._db.execute("ROLLBACK TO fixture_caller")
        finally:
            if a._db.in_transaction:
                a._db.execute("RELEASE fixture_caller")
        assert snapshot(a) == snapshot(b) == before
        a._db.execute("CREATE TEMP TABLE fixture_witness(value TEXT)")
        # The TEMP witness itself must not suppress the normal store path.
        current(a, S0, None)
        a._db.execute("BEGIN")
        try:
            a._db.execute("INSERT INTO temp.fixture_witness VALUES ('pending')")
            assert plan(a).state == "hold"
            assert a._db.in_transaction
            assert a._db.execute("SELECT value FROM temp.fixture_witness").fetchone()[0] == "pending"
        finally:
            if a._db.in_transaction:
                a._db.execute("ROLLBACK")
        assert a._db.execute("SELECT count(*) FROM temp.fixture_witness").fetchone()[0] == 0
        assert snapshot(a) == snapshot(b) == before


def test_stale_active_is_not_released_and_late_receipt_does_not_refresh_observation():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        p1 = read(b).active
        held = snapshot(a)
        for _ in range(2):
            assert complete(b, S0, p1, R1, b"fixture one", now=132, completed_at=131).state == "hold"
            assert plan(b, S0, O1, K1, 132).state == "hold"
            # Even fresh unrelated observations cannot clear the unresolved plan after time elapsed.
            newer = Observation(I, O2.fingerprint, O2.kind, 9999)
            assert plan(b, S0, newer, K2, 10000).state == "hold"
            current(a, S0, p1)
            assert snapshot(a) == snapshot(b) == held
    # Same exact observed record at the inclusive freshness boundary succeeds.
    with duo() as (a, b):
        assert plan(a).state == "planned"
        active = read(b).active
        assert complete(b, S0, active, R1, b"fixture one", now=131, completed_at=131).state == "applied"
        assert read(a).record.baseline.state_generation == 8


@contextmanager
def fail_second_write(store, clause):
    """Fixture-only TEMP trigger; prove the first main-table edit was visible."""
    db = store._db
    observed = []

    def marker():
        observed.append(True)
        return 0

    db.create_function("fixture_txn_marker", 0, marker)
    db.execute("CREATE TEMP TRIGGER fixture_fault " + clause
               + " BEGIN SELECT fixture_txn_marker(); SELECT RAISE(ABORT, 'fixture fault'); END")
    try:
        yield observed
    finally:
        # A broken candidate must not leak a fixture transaction.
        if db.in_transaction:
            db.rollback()
        db.execute("DROP TRIGGER IF EXISTS temp.fixture_fault")
        db.create_function("fixture_txn_marker", 0, None)


def test_plan_rollback_leaves_no_partial_event_or_active_claim():
    with duo() as (a, b):
        before = snapshot(a)
        # record_plan inserts the planned event before it sets tasks.active_key.
        # The trigger fires only if that earlier write is already visible.
        clause = (
            "BEFORE UPDATE OF active_key ON main.periodic_tasks "
            "WHEN NEW.active_key IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM main.periodic_events WHERE task_key=NEW.task_key "
            "AND event_key=NEW.active_key AND status='planned')"
        )
        with fail_second_write(a, clause) as observed:
            result = plan(a)
            assert (result.state, result.reason) == ("hold", "store_unavailable")
            assert not a._db.in_transaction
            assert observed == [True]
        current(a, S0, None)
        current(b, S0, None)
        assert snapshot(a) == snapshot(b) == before


def test_completion_rollback_preserves_entire_previous_record_and_active_claim():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        active = read(b).active
        before = snapshot(a)
        # apply_completion updates tasks' state/record/active pointer before
        # marking the event applied. That pointer was not NULL at entry.
        clause = (
            "BEFORE UPDATE OF status ON main.periodic_events "
            "WHEN NEW.status='applied' AND EXISTS ("
            "SELECT 1 FROM main.periodic_tasks WHERE task_key=NEW.task_key "
            "AND active_key IS NULL)"
        )
        with fail_second_write(a, clause) as observed:
            result = complete(a, S0, active, R1, b"fixture one")
            assert (result.state, result.reason) == ("hold", "store_unavailable")
            assert not a._db.in_transaction
            assert observed == [True]
        current(a, S0, active)
        current(b, S0, active)
        assert snapshot(a) == snapshot(b) == before


def test_lost_result_observes_committed_record_without_reapplying():
    class FixtureReplyLost(Exception):
        pass

    with duo() as (a, b):
        assert plan(a).state == "planned"
        active = read(a).active

        def request_with_lost_reply():
            assert complete(a, S0, active, R1, b"fixture one").state == "applied"
            raise FixtureReplyLost()

        try:
            request_with_lost_reply()
        except FixtureReplyLost:
            pass
        else:
            raise AssertionError("reply loss fixture was not exercised")
        # A different connection must observe the only applied generation.
        visible = read(b)
        assert visible.active is None
        s1 = visible.record
        assert s1.baseline.state_generation == 8
        assert s1.baseline.fingerprint == O1.fingerprint
        assert s1.state_digest == H(b"fixture one")
        assert (s1.last_event_key, s1.last_run_id) == (K1, R1)
        before = snapshot(b)
        # These calls check that stale/replayed requests do not mutate state.
        # They are not an automatic transport retry or an actual side effect.
        assert complete(b, S0, active, R1, b"fixture one").state == "hold"
        assert plan(b, s1, O2, K1, 104).state == "hold"
        current(a, s1, None)
        assert snapshot(a) == snapshot(b) == before


def test_uncertain_completion_never_releases_active_or_writes_new_state():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        active = read(a).active
        before = snapshot(a)
        for _ in range(2):
            assert complete(b, S0, active, R1, b"fixture one", outcome="unknown").state == "hold"
            assert complete(b, S0, active, R1, b"fixture one", completion_verified=False).state == "hold"
            assert plan(b).state == "existing"
            current(a, S0, active)
            assert snapshot(a) == snapshot(b) == before


def test_memory_store_requires_explicit_bootstrap_and_does_not_recreate_on_read():
    name = uuid.uuid4().hex
    a = MemoryState(name, store_incarnation="fixture-store")
    wrong = None
    try:
        assert read(a).state == "hold"
        assert snapshot(a) == ()
        assert a.initialize().state == "initialized"
        empty_schema = snapshot(a)
        assert read(a).state == "hold"
        assert snapshot(a) == empty_schema
        assert a.bootstrap(identity=I, identity_verified=True, record=S0,
                           instructions=INSTRUCTIONS, state=ZERO).state == "bootstrapped"
        before = snapshot(a)
        assert a.initialize().state == "hold"
        assert a.bootstrap(identity=I, identity_verified=True, record=S0,
                           instructions=INSTRUCTIONS, state=ZERO).state == "hold"
        wrong = MemoryState(name, store_incarnation="other-fixture-store")
        assert read(wrong).state == "hold"
        assert wrong.initialize().state == "hold"
        assert snapshot(a) == before
    finally:
        if wrong is not None:
            wrong.close()
        a.close()
    # Shared in-memory state disappears after its last connection closes.
    # This is not disk durability proof, and ordinary reads must not recreate it.
    reopened = MemoryState(name, store_incarnation="fixture-store")
    try:
        assert read(reopened).state == "hold"
        assert snapshot(reopened) == ()
    finally:
        reopened.close()


def test_canonical_observation_and_completion_plan_are_not_numeric_aliases():
    # Python equality regards 101 and 101.0 as equal, but the canonical wire
    # record must remain byte-consistent across the SQLite readback.
    with duo() as (a, b):
        assert plan(a).state == "planned"
        active = read(a).active
        aliased = replace(O1, observed_at=101.0)
        assert aliased == O1 and type(aliased.observed_at) is float
        before = snapshot(a)
        result = plan(b, S0, aliased, K1, 102)
        assert (result.state, result.reason) == ("hold", "event_key_conflict")
        for observation, receipt_plan in (
            (aliased, active),
            (O1, replace(active, observation=aliased)),
            (aliased, replace(active, observation=aliased)),
        ):
            receipt = Completion(receipt_plan, R1, H(b"fixture one"), "completed", 102)
            result = b.apply_completion(identity=I, identity_verified=True,
                observation_order_verified=True, expected=S0, observation=observation,
                event_key=K1, expected_run_id=R1, candidate_state=b"fixture one",
                completion=receipt, completion_verified=True, now=102, max_age=30)
            assert (result.state, result.reason) == ("hold", "completion_binding_mismatch")
            current(a, S0, active)
            assert snapshot(a) == snapshot(b) == before
        assert complete(b, S0, active, R1, b"fixture one").state == "applied"
        assert read(a).record.baseline.state_generation == 8
        assert type(read(a).record.baseline.confirmed_observed_at) is int


def test_same_task_source_or_scope_cannot_bootstrap_a_second_record():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        p1 = read(a).active
        assert complete(a, S0, p1, R1, b"fixture one").state == "applied"
        latest = read(a).record
        assert plan(a, latest, O2, K2, 104).state == "planned"
        old_active = read(a).active
        before = snapshot(a)
        # The same authenticated opaque task identifier cannot be registered
        # afresh just because the observation source or scope changed.
        cases = (
            (dict(source="other-source"), True, "task_exists", "identity_mismatch"),
            (dict(scope="other-scope"), True, "task_exists", "identity_mismatch"),
            (dict(source="other-source", scope="other-scope"), True, "task_exists", "identity_mismatch"),
            (dict(source_generation="g2"), True, "task_exists", "identity_mismatch"),
            (dict(schema=2), True, "invalid_identity", "invalid_identity"),
            (dict(schema=True), True, "invalid_identity", "invalid_identity"),
            (dict(task="unverified-other-task"), False, "identity_unverified", "identity_unverified"),
        )
        for changes, proof, bootstrap_reason, read_reason in cases:
            other = replace(I, **changes)
            seed = replace(S0, baseline=replace(S0.baseline, identity=other))
            result = b.bootstrap(identity=other, identity_verified=proof, record=seed,
                                 instructions=INSTRUCTIONS, state=ZERO)
            assert (result.state, result.reason) == ("hold", bootstrap_reason)
            result = b.read(identity=other, identity_verified=proof)
            assert (result.state, result.reason) == ("hold", read_reason)
            current(a, latest, old_active)
            assert snapshot(a) == snapshot(b) == before


def test_distinct_verified_owner_or_opaque_task_keeps_separate_binding():
    with duo() as (a, b):
        assert plan(a).state == "planned"
        p1 = read(a).active
        assert complete(a, S0, p1, R1, b"fixture one").state == "applied"
        latest = read(a).record
        assert plan(a, latest, O2, K2, 104).state == "planned"
        old_active = read(a).active
        for other in (
            replace(I, task="other-stable-task"),
            replace(I, owner="other-owner"),
            replace(I, task="other-stable-task-2", source="other-source", scope="other-scope"),
        ):
            seed = replace(S0, baseline=replace(S0.baseline, identity=other))
            observation = replace(O1, identity=other)
            assert b.bootstrap(identity=other, identity_verified=True, record=seed,
                               instructions=INSTRUCTIONS, state=ZERO).state == "bootstrapped"
            planned = b.record_plan(identity=other, identity_verified=True,
                observation_order_verified=True, expected=seed, observation=observation,
                event_key=K1, now=102, max_age=30)
            assert planned.state == "planned"
            body = b"fixture separate"
            receipt = Completion(planned.active, R1, H(body), "completed", 102)
            applied = b.apply_completion(identity=other, identity_verified=True,
                observation_order_verified=True, expected=seed, observation=observation,
                event_key=K1, expected_run_id=R1, candidate_state=body,
                completion=receipt, completion_verified=True, now=102, max_age=30)
            assert applied.state == "applied"
            other_current = b.read(identity=other, identity_verified=True)
            assert other_current.record.baseline.identity == other
            assert other_current.record.baseline.state_generation == 8
            assert other_current.active is None
            current(a, latest, old_active)
