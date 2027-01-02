"""Private-state transaction experiment for synthetic in-memory SQLite only.

This module has no production path, file store, scheduler, transport or run
adapter. A recorded plan is inert, not a durable dispatch claim. Verification
flags are caller prerequisites, not authorization. The shared memory database
only demonstrates transaction semantics; it cannot prove crash durability.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import re
import sqlite3

from .periodic_observation import Baseline, Identity, Observation, _identity, _identifier
from .periodic_transition import (
    Completion, Plan, StateRecord, _completion, _plan, _record,
    plan_observation, propose_transition,
)

MAX_BYTES = 65536
MAX_EVENT_ROWS = 4096


@dataclass(frozen=True)
class Result:
    state: str
    reason: str
    record: StateRecord | None = None
    active: Plan | None = None


class _Hold(Exception):
    pass


def _require(ok, reason):
    if not ok:
        raise _Hold(reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def _wire(value):
    return _canonical(asdict(value))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "invalid_record")
        result[key] = value
    return result


def _fields(value, *names):
    _require(type(value) is dict and set(value) == set(names), "invalid_record")
    return value


def _decode_identity(value):
    return Identity(**_fields(value, "owner", "task", "source", "scope", "schema", "source_generation"))


def _decode_baseline(value):
    fields = dict(_fields(value, "identity", "state_generation", "fingerprint", "kind", "confirmed_observed_at"))
    fields["identity"] = _decode_identity(fields["identity"])
    return Baseline(**fields)


def _decode_record(value):
    fields = dict(_fields(value, "baseline", "instructions_digest", "state_digest", "last_event_key", "last_run_id"))
    fields["baseline"] = _decode_baseline(fields["baseline"])
    record = StateRecord(**fields)
    _require(_record(record), "invalid_record")
    return record


def _decode_observation(value):
    fields = dict(_fields(value, "identity", "fingerprint", "kind", "observed_at"))
    fields["identity"] = _decode_identity(fields["identity"])
    return Observation(**fields)


def _decode_plan(value):
    fields = dict(_fields(value, "previous", "observation", "event_key"))
    fields["previous"] = _decode_record(fields["previous"])
    fields["observation"] = _decode_observation(fields["observation"])
    plan = Plan(**fields)
    _require(_plan(plan), "invalid_record")
    return plan


def _decode_completion(value):
    fields = dict(_fields(value, "plan", "run_id", "candidate_state_digest", "outcome", "completed_at"))
    fields["plan"] = _decode_plan(fields["plan"])
    completion = Completion(**fields)
    _require(_completion(completion), "invalid_record")
    return completion


def _unwire(raw, decode):
    _require(type(raw) is str and len(raw) <= MAX_BYTES, "invalid_record")
    item = decode(json.loads(raw, object_pairs_hook=_unique))
    _require(_wire(item) == raw, "invalid_record")
    return item


def _content_digest(value):
    _require(type(value) is bytes and len(value) <= MAX_BYTES, "invalid_content")
    return hashlib.sha256(value).hexdigest()


def _task_key(identity, verified):
    _require(verified is True, "identity_unverified")
    _require(_identity(identity), "invalid_identity")
    # Stable owner/task binding keeps all incarnations, sources and scopes on
    # one ledger. A changed full Identity requires an explicit future rebind.
    raw = _canonical([identity.owner, identity.task])
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


class MemoryState:
    """A caller-named, explicitly initialized shared synthetic memory database."""

    def __init__(self, name, *, store_incarnation):
        if type(name) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) is None:
            raise ValueError("invalid memory fixture name")
        if not _identifier(store_incarnation):
            raise ValueError("invalid store incarnation")
        self._incarnation = store_incarnation
        self._db = sqlite3.connect(
            f"file:periodic-fixture-{name}?mode=memory&cache=shared",
            uri=True, isolation_level=None, timeout=0)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA temp_store=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self, *, immediate=True):
        db = self._db
        _require(not db.in_transaction, "transaction_in_progress")
        databases = db.execute("PRAGMA database_list").fetchall()
        _require(all(name in ("main", "temp") and not path for _, name, path in databases)
                 and db.execute("PRAGMA foreign_keys").fetchone() == (1,)
                 and db.execute("PRAGMA temp_store").fetchone() == (2,)
                 and db.execute("PRAGMA synchronous").fetchone() == (2,), "invalid_store")
        # BEGIN must succeed before the rollback handler is installed.
        db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

    def _run(self, operation, *, initialize=False, immediate=True):
        try:
            with self._transaction(immediate=immediate) as db:
                if not initialize:
                    self._schema(db)
                return operation(db)
        except _Hold as exc:
            return Result("hold", str(exc))
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            busy = type(code) is int and (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            return Result("hold", "store_busy" if busy else "store_unavailable")
        except (ValueError, TypeError, OverflowError, KeyError, RecursionError):
            return Result("hold", "invalid_record")

    def _schema(self, db):
        exists = db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='periodic_schema'").fetchone()
        _require(exists is not None, "schema_missing")
        marker = db.execute("SELECT version, incarnation FROM main.periodic_schema").fetchall()
        _require(marker == [(1, self._incarnation)], "schema_mismatch")

    def initialize(self):
        """Explicit empty-memory-fixture initialization, never called on read."""
        def operation(db):
            _require(not db.execute("SELECT 1 FROM main.sqlite_master LIMIT 1").fetchone(), "schema_exists")
            db.execute("""CREATE TABLE main.periodic_schema (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                version INTEGER NOT NULL CHECK(version=1), incarnation TEXT NOT NULL)""")
            db.execute("INSERT INTO main.periodic_schema VALUES (1,1,?)", (self._incarnation,))
            db.execute("""CREATE TABLE main.periodic_tasks (
                task_key TEXT PRIMARY KEY NOT NULL, record TEXT NOT NULL,
                instructions BLOB NOT NULL, state BLOB NOT NULL, active_key TEXT)""")
            db.execute("""CREATE TABLE main.periodic_events (
                task_key TEXT NOT NULL REFERENCES periodic_tasks(task_key),
                event_key TEXT NOT NULL, plan TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('planned','applied')),
                run_id TEXT, receipt TEXT, applied_record TEXT,
                PRIMARY KEY(task_key,event_key), UNIQUE(task_key,run_id),
                CHECK((status='planned' AND run_id IS NULL AND receipt IS NULL AND applied_record IS NULL)
                   OR (status='applied' AND run_id IS NOT NULL AND receipt IS NOT NULL AND applied_record IS NOT NULL)))""")
            db.execute("""CREATE UNIQUE INDEX main.periodic_one_active
                ON periodic_events(task_key) WHERE status='planned'""")
            return Result("initialized", "schema_created")
        return self._run(operation, initialize=True)

    def _event(self, db, key, event_key):
        row = db.execute("""SELECT plan,status,run_id,receipt,applied_record FROM main.periodic_events
                          WHERE task_key=? AND event_key=?""", (key, event_key)).fetchone()
        if row is None:
            return None
        raw, status, run_id, receipt, applied = row
        plan = _unwire(raw, _decode_plan)
        baseline = plan.previous.baseline
        _require(plan.event_key == event_key and _task_key(baseline.identity, True) == key
                 and plan.observation.identity == baseline.identity
                 and plan.observation.observed_at > baseline.confirmed_observed_at
                 and (plan.observation.fingerprint, plan.observation.kind) != (baseline.fingerprint, baseline.kind),
                 "invalid_record")
        if status == "planned":
            _require(run_id is None and receipt is None and applied is None, "invalid_record")
            return plan, status, None, None
        _require(status == "applied" and _identifier(run_id), "invalid_record")
        completion = _unwire(receipt, _decode_completion)
        record = _unwire(applied, _decode_record)
        observation = plan.observation
        expected = StateRecord(
            Baseline(plan.previous.baseline.identity, plan.previous.baseline.state_generation + 1,
                     observation.fingerprint, observation.kind, observation.observed_at),
            plan.previous.instructions_digest, completion.candidate_state_digest, event_key, run_id)
        _require(completion.outcome == "completed" and completion.run_id == run_id
                 and _wire(completion.plan) == raw and _wire(expected) == applied
                 and completion.completed_at >= observation.observed_at, "invalid_record")
        return plan, status, completion, record

    def _task(self, db, identity, key):
        row = db.execute("""SELECT record,instructions,state,active_key FROM main.periodic_tasks
                          WHERE task_key=?""", (key,)).fetchone()
        _require(row is not None, "task_missing")
        raw, instructions, state, active_key = row
        record = _unwire(raw, _decode_record)
        _require(record.baseline.identity == identity, "identity_mismatch")
        _require(_task_key(record.baseline.identity, True) == key
                 and _content_digest(instructions) == record.instructions_digest
                 and _content_digest(state) == record.state_digest, "invalid_record")
        if record.last_event_key is None:
            _require(db.execute("""SELECT 1 FROM main.periodic_events
                                 WHERE task_key=? AND status='applied' LIMIT 1""", (key,)).fetchone() is None,
                     "history_conflict")
        else:
            latest = self._event(db, key, record.last_event_key)
            _require(latest is not None and latest[1] == "applied"
                     and latest[2].run_id == record.last_run_id and _wire(latest[3]) == raw,
                     "history_conflict")
        planned = db.execute("""SELECT event_key FROM main.periodic_events
                              WHERE task_key=? AND status='planned'""", (key,)).fetchall()
        _require(planned == ([] if active_key is None else [(active_key,)]), "active_conflict")
        active = None
        if active_key is not None:
            event = self._event(db, key, active_key)
            _require(event is not None and event[1] == "planned"
                     and _wire(event[0].previous) == raw, "active_conflict")
            active = event[0]
        return record, active

    def bootstrap(self, *, identity, identity_verified, record, instructions, state):
        """Explicit synthetic task setup; an existing record is never replaced."""
        def operation(db):
            key = _task_key(identity, identity_verified)
            _require(_record(record) and record.baseline.identity == identity
                     and record.last_event_key is None, "invalid_bootstrap")
            _require(_content_digest(instructions) == record.instructions_digest
                     and _content_digest(state) == record.state_digest, "digest_mismatch")
            _require(db.execute("SELECT 1 FROM main.periodic_tasks WHERE task_key=?", (key,)).fetchone() is None,
                     "task_exists")
            db.execute("INSERT INTO main.periodic_tasks VALUES (?,?,?,?,NULL)",
                       (key, _wire(record), instructions, state))
            return Result("bootstrapped", "new_fixture", record)
        return self._run(operation)

    def read(self, *, identity, identity_verified):
        def operation(db):
            key = _task_key(identity, identity_verified)
            record, active = self._task(db, identity, key)
            return Result("current", "observed", record, active)
        return self._run(operation, immediate=False)

    def record_plan(self, *, identity, identity_verified, observation_order_verified,
                    expected, observation, event_key, now, max_age):
        """Store only an inert plan; this does not authorize or start anything."""
        def operation(db):
            key = _task_key(identity, identity_verified)
            current, active = self._task(db, identity, key)
            _require(_record(expected) and _wire(expected) == _wire(current), "state_conflict")
            _require(_identifier(event_key), "invalid_event_key")
            event = self._event(db, key, event_key)
            if event is not None and event[1] == "applied":
                return Result("hold", "historical_event")
            result = plan_observation(
                identity=identity, identity_verified=identity_verified,
                observation_order_verified=observation_order_verified, expected=expected,
                current=current, observation=observation, event_key=event_key, active=active,
                now=now, max_age=max_age)
            if result.state == "existing":
                _require(_wire(observation) == _wire(active.observation), "event_key_conflict")
                return Result("existing", result.reason, current, active)
            if result.state != "propose":
                return Result(result.state, result.reason)
            _require(db.execute("SELECT count(*) FROM main.periodic_events WHERE task_key=?", (key,)).fetchone()[0]
                     < MAX_EVENT_ROWS, "ledger_full")
            db.execute("INSERT INTO main.periodic_events VALUES (?,?,?,'planned',NULL,NULL,NULL)",
                       (key, event_key, _wire(result.plan)))
            changed = db.execute("""UPDATE main.periodic_tasks SET active_key=?
                                   WHERE task_key=? AND record=? AND active_key IS NULL""",
                                 (event_key, key, _wire(expected))).rowcount
            _require(changed == 1, "state_conflict")
            return Result("planned", result.reason, current, result.plan)
        return self._run(operation)

    def apply_completion(self, *, identity, identity_verified, observation_order_verified,
                         expected, observation, event_key, expected_run_id, candidate_state,
                         completion, completion_verified, now, max_age):
        """Atomically apply a verified pure proposal in the synthetic database."""
        def operation(db):
            key = _task_key(identity, identity_verified)
            current, active = self._task(db, identity, key)
            _require(_record(expected) and _wire(expected) == _wire(current), "state_conflict")
            _require(_identifier(event_key) and _identifier(expected_run_id), "invalid_candidate")
            _require(active is not None and active.event_key == event_key, "active_binding_mismatch")
            digest = _content_digest(candidate_state)
            result = propose_transition(
                identity=identity, identity_verified=identity_verified,
                observation_order_verified=observation_order_verified, expected=expected,
                current=current, observation=observation, active=active, expected_run_id=expected_run_id,
                candidate_state_digest=digest, completion=completion, completion_verified=completion_verified,
                now=now, max_age=max_age)
            if result.state != "propose":
                return Result(result.state, result.reason)
            # Dataclass numeric equality is looser than the canonical ledger
            # representation. Do not create a record that cannot be read back.
            _require(_wire(observation) == _wire(active.observation)
                     and _wire(completion.plan) == _wire(active), "completion_binding_mismatch")
            _require(db.execute("SELECT 1 FROM main.periodic_events WHERE task_key=? AND run_id=?",
                                (key, expected_run_id)).fetchone() is None, "historical_run")
            next_raw = _wire(result.proposed)
            changed = db.execute("""UPDATE main.periodic_tasks SET record=?,state=?,active_key=NULL
                                   WHERE task_key=? AND record=? AND active_key=?""",
                                 (next_raw, candidate_state, key, _wire(expected), event_key)).rowcount
            _require(changed == 1, "state_conflict")
            changed = db.execute("""UPDATE main.periodic_events SET status='applied',run_id=?,receipt=?,applied_record=?
                                   WHERE task_key=? AND event_key=? AND status='planned' AND plan=?""",
                                 (expected_run_id, _wire(completion), next_raw, key, event_key, _wire(active))).rowcount
            _require(changed == 1, "active_conflict")
            return Result("applied", result.reason, result.proposed)
        return self._run(operation)
