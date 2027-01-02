"""Anonymous final-counter report oracles; no provider, logs, launch, or live ledger.

These fixtures do not parse usage streams (bench/agent_runs.py already does).
They describe a future comparison receipt, not an implementation of collection,
deduplication, profile selection, C acceptance, or evidence of a measured C arm.
The fixture supplies request IDs and quality flags, not their provenance or
the linkage to actual observations. Missing required input/output makes this
receipt incomplete; it must never erase a physically issued request from a
future independently verified collector.
"""
from dataclasses import dataclass, replace

OBSERVATIONS = tuple(f"fixture-{i}" for i in range(1, 8))


@dataclass(frozen=True)
class Counter:
    request_id: str
    observation_id: str
    logical_id: str
    kind: str
    prompt_input: int
    output: int
    cache_read: int | None
    write_recorded: int | None
    write_verified: int | None


def _token(value, *, optional=False):
    return (optional and value is None) or (type(value) is int and value >= 0)


def _column(rows, field):
    values = [getattr(row, field) for row in rows]
    observed = [v for v in values if v is not None]
    return dict(observed=len(observed), missing=len(values)-len(observed),
                observed_sum=sum(observed), total=sum(observed) if len(observed)==len(values) else None)


def _summary(rows, quality):
    # None means an arm was not measured; it never becomes an observed zero.
    if rows is None:
        if quality is not None:
            raise ValueError("quality without measured counters")
        return None
    if type(rows) not in (list, tuple) or type(quality) not in (list, tuple):
        raise ValueError("invalid counter or quality evidence")
    unique = {}
    repeated_records = 0
    logical = set()
    repeated_requests = 0
    for row in rows:
        if (type(row) is not Counter or not isinstance(row.request_id, str) or not row.request_id
                or not isinstance(row.logical_id, str) or not row.logical_id
                or row.observation_id not in OBSERVATIONS or row.kind not in ("tool", "final")
                or not _token(row.prompt_input) or not _token(row.output)
                or not all(_token(v, optional=True) for v in
                           (row.cache_read, row.write_recorded, row.write_verified))):
            raise ValueError("invalid final counter")
        if (any(v is not None and v > row.prompt_input for v in
                (row.cache_read, row.write_recorded, row.write_verified))
                or (row.cache_read is not None and row.write_verified is not None
                    and row.cache_read + row.write_verified > row.prompt_input)
                or (row.write_recorded is not None and row.write_verified is not None
                    and row.write_recorded != row.write_verified)):
            raise ValueError("incoherent token evidence")
        if row.request_id in unique:
            if unique[row.request_id] != row:
                raise ValueError("conflicting final counter for request")
            repeated_records += 1
            continue
        unique[row.request_id] = row
        key = (row.observation_id, row.kind, row.logical_id)
        repeated_requests += key in logical
        logical.add(key)
    if not unique:
        raise ValueError("missing measured counters")
    checked = {}
    for observation_id, passed in quality:
        if observation_id not in OBSERVATIONS or observation_id in checked or type(passed) is not bool:
            raise ValueError("invalid quality evidence")
        checked[observation_id] = passed
    measured = list(unique.values())
    prompt_input = sum(r.prompt_input for r in measured)
    read = _column(measured, "cache_read")
    recorded = _column(measured, "write_recorded")
    verified = _column(measured, "write_verified")
    return dict(requests=len(measured), tool_requests=sum(r.kind=="tool" for r in measured),
                final_requests=sum(r.kind=="final" for r in measured), prompt_input=prompt_input,
                output=sum(r.output for r in measured), read=read, write_recorded=recorded,
                write_verified=verified, recorded_zero=sum(r.write_recorded == 0 for r in measured),
                read_share=(read["total"], prompt_input) if read["total"] is not None and prompt_input else None,
                uncached=prompt_input-read["total"]-verified["total"]
                if read["total"] is not None and verified["total"] is not None else None,
                repeated_counter_records=repeated_records, repeated_logical_requests=repeated_requests,
                quality=(sum(checked.values()), len(checked), len(OBSERVATIONS)))


def _fixture(tool_count, *, repeated=False):
    # Arbitrary synthetic values, not reconstructed actual A/B or C counters.
    finals = [Counter(f"f{i}", obs, "answer", "final", 100, 5, 60, 0, None)
              for i, obs in enumerate(OBSERVATIONS)]
    tools = [Counter(f"t{i}", OBSERVATIONS[i % 7], f"step-{i}", "tool", 200, 10, 180, 0, None)
             for i in range(tool_count)]
    if repeated:
        tools[-1] = replace(tools[-1], observation_id=tools[0].observation_id, logical_id=tools[0].logical_id)
    return finals + tools


def _quality():
    return [(obs, True) for obs in OBSERVATIONS]


def _reject(rows, quality, reason):
    try:
        _summary(rows, quality)
    except ValueError as exc:
        assert str(exc) == reason
    else:
        raise AssertionError("invalid counter evidence was accepted")


def test_synthetic_abc_summary_does_not_invent_a_measured_c_or_cache_write():
    a = _summary(_fixture(11), _quality())
    b_rows = _fixture(4, repeated=True)
    b = _summary(b_rows + [b_rows[-1]], _quality())
    assert (a["requests"], a["tool_requests"], a["final_requests"],
            a["prompt_input"], a["output"], a["read_share"]) == (18, 11, 7, 2900, 145, (2400, 2900))
    assert (b["requests"], b["tool_requests"], b["final_requests"],
            b["prompt_input"], b["output"], b["read_share"]) == (11, 4, 7, 1500, 75, (1140, 1500))
    for arm, n, read_sum in ((a, 18, 2400), (b, 11, 1140)):
        assert arm["quality"] == (7, 7, 7)
        assert arm["read"] == dict(observed=n, missing=0, observed_sum=read_sum, total=read_sum)
        assert arm["write_recorded"] == dict(observed=n, missing=0, observed_sum=0, total=0)
        assert arm["recorded_zero"] == n
        assert arm["write_verified"] == dict(observed=0, missing=n, observed_sum=0, total=None)
        assert arm["uncached"] is None
    # Repeated logical occurrences with separate request IDs were distinct
    # issued requests, not proof of billed usage. Only an identical final-counter
    # record is deduplicated.
    assert (a["repeated_counter_records"], a["repeated_logical_requests"]) == (0, 0)
    assert (b["repeated_counter_records"], b["repeated_logical_requests"]) == (1, 1)
    assert _summary(None, None) is None


def test_synthetic_future_arm_mixed_evidence_stays_partial():
    rows = _fixture(1)
    rows[0] = replace(rows[0], cache_read=None, write_recorded=None)
    rows[1] = replace(rows[1], cache_read=0, write_verified=0)
    partial = _summary(rows, _quality()[:-1] + [(OBSERVATIONS[-1], False)])
    assert partial["read"] == dict(observed=7, missing=1, observed_sum=480, total=None)
    assert partial["write_recorded"] == dict(observed=7, missing=1, observed_sum=0, total=None)
    assert partial["write_verified"] == dict(observed=1, missing=7, observed_sum=0, total=None)
    assert partial["recorded_zero"] == 7
    assert partial["read_share"] is None and partial["uncached"] is None
    assert partial["quality"] == (6, 7, 7)
    full = _summary([replace(r, write_verified=0) for r in _fixture(1)], _quality())
    assert full["write_verified"]["total"] == 0 and full["uncached"] == 300
    incomplete = _summary(_fixture(1), _quality()[:-1])
    assert incomplete["quality"] == (6, 6, 7)


def test_conflicting_duplicate_or_malformed_final_counter_is_not_aggregated():
    rows = _fixture(1)
    _reject(rows + [replace(rows[0], prompt_input=999)], _quality(),
            "conflicting final counter for request")
    for value in (True, -1, 1.0):
        _reject([replace(rows[0], cache_read=value)], _quality(), "invalid final counter")
    _reject([replace(rows[0], cache_read=101)], _quality(), "incoherent token evidence")
    _reject([replace(rows[0], write_recorded=50, write_verified=50)], _quality(), "incoherent token evidence")
    _reject([replace(rows[0], write_verified=1)], _quality(), "incoherent token evidence")
    _reject(rows, _quality() + [_quality()[0]], "invalid quality evidence")
    _reject(rows, [(OBSERVATIONS[0], 1)], "invalid quality evidence")
    _reject(rows, None, "invalid counter or quality evidence")
    _reject(None, _quality(), "quality without measured counters")
    _reject([], _quality(), "missing measured counters")


def test_reported_ab_difference_is_arithmetic_not_a_measured_c():
    # The aggregate report values are provided facts, not fabricated per-request
    # records. 13,906 is B's identified duplicate input, not confirmed savings.
    a_requests, a_input, a_read = 18, 249422, 233856
    b_requests, b_input, b_duplicate_input = 11, 150043, 13906
    assert a_requests-b_requests == 7 and a_input-b_input == 99379
    assert a_input-a_read == 15566  # uncached + write residual; true uncached is unknown
    assert b_input-b_duplicate_input == 136137  # arithmetic only
    assert _summary(None, None) is None  # C is still unmeasured
