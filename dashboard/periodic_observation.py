"""Pure comparison of a verified periodic task observation.

These results describe observations, not permission to run an agent. The
caller must authenticate the source and scope, and validate the canonical
semantic fingerprint before supplying it. No I/O or state update happens here.
"""
from dataclasses import dataclass
import math
import re


@dataclass(frozen=True)
class Identity:
    owner: str
    task: str
    source: str
    scope: str
    schema: int
    source_generation: str


@dataclass(frozen=True)
class Baseline:
    identity: Identity
    state_generation: int
    fingerprint: str
    kind: str
    confirmed_observed_at: float


@dataclass(frozen=True)
class Observation:
    identity: Identity
    fingerprint: str
    kind: str
    observed_at: float


@dataclass(frozen=True)
class Decision:
    state: str
    reason: str


def _identifier(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and all(ord(char) >= 32 and ord(char) != 127 for char in value))


def _identity(value):
    return (type(value) is Identity
            and type(value.schema) is int and value.schema == 1
            and all(_identifier(field) for field in (
                value.owner, value.task, value.source, value.scope,
                value.source_generation)))


def _generation(value):
    return type(value) is int and 1 <= value < 2**63


def _semantic(fingerprint, kind):
    return (type(fingerprint) is str and re.fullmatch(r"[0-9a-f]{64}", fingerprint) is not None
            and type(kind) is str and kind in ("normal", "anomaly"))


def _time(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def compare_observation(*, identity, identity_verified, baseline, observation,
                        expected_generation, now, max_age):
    """Return unchanged, changed, anomaly, or unknown, without side effects.

    identity_verified is an explicit claim from the trusted caller, not an
    authentication mechanism. The confirmed baseline generation is separate
    from the source incarnation. The caller must supply a common trusted clock
    domain. This function cannot arbitrate concurrent writers; a future caller
    must revalidate generation before any action.
    """
    if identity_verified is not True:
        return Decision("unknown", "identity_unverified")
    if not _identity(identity):
        return Decision("unknown", "invalid_identity")
    if baseline is None:
        return Decision("unknown", "baseline_missing")
    if (type(baseline) is not Baseline or not _identity(baseline.identity)
            or not _generation(baseline.state_generation)
            or not _semantic(baseline.fingerprint, baseline.kind)
            or not _time(baseline.confirmed_observed_at)):
        return Decision("unknown", "invalid_baseline")
    if baseline.identity != identity:
        return Decision("unknown", "identity_mismatch")
    if not _generation(expected_generation):
        return Decision("unknown", "invalid_generation")
    if baseline.state_generation != expected_generation:
        return Decision("unknown", "generation_mismatch")
    if observation is None:
        return Decision("unknown", "observation_unavailable")
    if (type(observation) is not Observation or not _identity(observation.identity)
            or not _semantic(observation.fingerprint, observation.kind)
            or not _time(observation.observed_at)):
        return Decision("unknown", "invalid_observation")
    if observation.identity != identity:
        return Decision("unknown", "identity_mismatch")
    if not _time(now) or not _time(max_age) or not 0 < max_age <= 86400:
        return Decision("unknown", "invalid_clock")
    if baseline.confirmed_observed_at > now:
        return Decision("unknown", "clock_before_baseline")
    if observation.observed_at > now:
        return Decision("unknown", "future_observation")
    if observation.observed_at < baseline.confirmed_observed_at:
        return Decision("unknown", "observation_precedes_baseline")
    if now - observation.observed_at > max_age:
        return Decision("unknown", "stale_observation")
    if (observation.fingerprint, observation.kind) == (baseline.fingerprint, baseline.kind):
        return Decision("unchanged", "same")
    # Same-timestamp changes cannot establish an order without a separate
    # verified sequence. Never treat that ambiguity as a new event.
    if observation.observed_at == baseline.confirmed_observed_at:
        return Decision("unknown", "observation_order_unknown")
    if observation.kind == "anomaly":
        return Decision("anomaly", "verified_anomaly")
    return Decision("changed", "verified_change")
