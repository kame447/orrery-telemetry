#!/usr/bin/env python3
"""Replay the legacy and declared-CI decisions without agents, Mail, or GitHub.

Run from this checkout with PYTHONPATH=. python3 experiments/idle-watch/declared_ci_replay.py.
All elapsed times are virtual seconds. Callback/query counts are test doubles,
not delivered messages or HTTP requests. Each replay owns a temporary registry.
"""
from __future__ import annotations

import json
from statistics import median
from tempfile import TemporaryDirectory

from dashboard import idle_watch as iw, idle_watch_ci as ci

PROJECT = "/synthetic-project"
PARENT = "Parent"
RUN = ci.Run("example/replay", 123, "a" * 40, 1)
REPETITIONS = 3
DURATION = 1200
STEP = 10
SCENARIOS = ("pending", "completed_at_300", "unregistered", "expired_at_300", "lookup_error", "done")


def roster(child="wait"):
    return [
        dict(name=PARENT, project_key=PROJECT, running=True, mail_linked=True,
             parent_agent=None, act_state="wait", session_action_revision="session-a"),
        dict(name="Child", project_key=PROJECT, running=True, mail_linked=True,
             parent_agent=PARENT, act_state=child),
    ]


def replay(policy, scenario):
    clock = 1000
    wakes, notices, queries = [], [], []
    cfg = {**iw.DEFAULTS, "parent": PARENT, "seconds": 180,
           "max_resends": 0, "wait_policy": policy}
    with TemporaryDirectory(prefix="orrery-idle-replay-") as runtime:
        registry = ci.Registry(runtime)
        if policy == "declared_ci" and scenario != "unregistered":
            registry.register(PROJECT, PARENT, "session-a",
                              "done" if scenario == "done" else "ci",
                              () if scenario == "done" else (RUN,),
                              300 if scenario == "expired_at_300" else 21600, clock)

        def query(run):
            assert run == RUN
            queries.append(clock - 1000)
            if scenario == "lookup_error":
                return None
            if scenario == "completed_at_300" and clock - 1000 >= 300:
                return "completed", "success"
            return "pending", "in_progress"

        monitor = ci.Monitor(registry, query)

        def wake(project, settings, evidence, attempt):
            if policy == "declared_ci":
                assert monitor.claim(project, settings, roster(), clock, settings["_ci_ticket"])
            wakes.append(clock - 1000)
            return "sent"

        def human_notice(*args):
            notices.append(clock - 1000)

        watch = iw.IdleWatch({PROJECT: cfg}, wake, human_notice,
                             condition=monitor.evaluate, notify_unknown=human_notice)
        watch.tick(roster("work"), clock, clock)
        for elapsed in range(STEP, DURATION + 1, STEP):
            clock = 1000 + elapsed
            watch.tick(roster(), clock, clock)

    return {
        "parent_callback_count": len(wakes),
        "human_callback_count": len(notices),
        "ci_query_stub_calls": len(queries),
        "first_parent_virtual_s": wakes[0] if wakes else None,
        "first_human_virtual_s": notices[0] if notices else None,
    }


def main():
    results = []
    for scenario in SCENARIOS:
        for policy in ("legacy", "declared_ci"):
            samples = [replay(policy, scenario) for _ in range(REPETITIONS)]
            assert all(sample == samples[0] for sample in samples), "replay changed between repetitions"
            metrics = {
                key: median(sample[key] for sample in samples) if value is not None else None
                for key, value in samples[0].items()
            }
            results.append({"scenario": scenario, "policy": policy, "n": len(samples),
                            "median": metrics, "samples": samples})
    print(json.dumps({
        "decision_source_commit": "e5815d6206cd8f2d2dac11e38bb0c6fcabc7c6b1",
        "method": "synthetic roster and virtual clock; injected query and delivery callbacks",
        "real_agents": 0, "synthetic_agents": 2,
        "duration_virtual_s": DURATION, "tick_virtual_s": STEP,
        "idle_threshold_s": 180, "unknown_threshold_s": iw.DEFAULTS["unknown_seconds"],
        "results": results,
    }, indent=2))


if __name__ == "__main__":
    main()
