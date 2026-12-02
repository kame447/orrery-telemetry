"""Read-only pytest telemetry for the one-shot OS comparison."""

from collections import defaultdict
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import RLock
import time
import xml.etree.ElementTree as ET

import pytest


def shard_plan(counts, shard_count):
    """Keep files intact and balance the number of collected cases."""
    weights = [0] * shard_count
    assignments = {}
    for path, count in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])):
        shard = min(range(shard_count), key=weights.__getitem__)
        assignments[path] = shard
        weights[shard] += count
    return assignments


def reason_fields(reason):
    message = str(reason).strip()
    digest = hashlib.sha256(message.encode()).hexdigest()
    private = re.search(
        r"(?i)(authorization|password|api[_ -]?key|bearer\s|access[_ -]?token|https?://)",
        message,
    )
    return {
        "reason": "[redacted]" if private else message.split("\n", 1)[0][:500],
        "reason_sha256": digest,
    }


class Measurements:
    def __init__(self, config):
        self.config = config
        self.directory = Path(os.environ["ORRERY_CI_PROFILE_DIR"])
        self.directory.mkdir(parents=True, exist_ok=True)
        worker_input = getattr(config, "workerinput", {})
        self.worker = worker_input.get("workerid", "main")
        self.is_controller = not worker_input and bool(config.getoption("numprocesses", default=0))
        if self.is_controller:
            self.worker = "controller"
        self.shard = int(os.environ.get("ORRERY_CI_SHARD_INDEX", "0"))
        self.shard_count = int(os.environ.get("ORRERY_CI_SHARD_COUNT", "1"))
        if not 0 <= self.shard < self.shard_count:
            raise ValueError("invalid CI shard index")
        self.active_case = None
        self.lock = RLock()
        self.stream = (self.directory / f"events-{self.worker}.jsonl").open(
            "w", encoding="utf-8", buffering=1
        )
        self.patch = pytest.MonkeyPatch()
        if not self.is_controller:
            self.track_subprocesses()

    def emit(self, event, **fields):
        record = {"event": event, "worker": self.worker, "time": time.time(), **fields}
        with self.lock:
            self.stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def track_subprocesses(self):
        original_init = subprocess.Popen.__init__

        @wraps(original_init)
        def start(child, *args, **kwargs):
            start_time = time.time()
            owner = self.active_case
            try:
                original_init(child, *args, **kwargs)
            except OSError as error:
                self.emit("process-start-error", nodeid=owner, kind=type(error).__name__)
                raise
            child._orrery_ci_measure = (owner, start_time)
            child._orrery_ci_measure_exited = False
            self.emit("process-start", nodeid=owner, pid=child.pid, started_at=start_time)

        def watch(operation):
            original = getattr(subprocess.Popen, operation)

            @wraps(original)
            def observed(child, *args, **kwargs):
                context = getattr(child, "_orrery_ci_measure", None)
                try:
                    return original(child, *args, **kwargs)
                except subprocess.TimeoutExpired:
                    if context is not None:
                        self.emit("process-timeout", nodeid=context[0], pid=child.pid, operation=operation)
                    raise
                finally:
                    if context is not None and child.returncode is not None:
                        with self.lock:
                            if not child._orrery_ci_measure_exited:
                                child._orrery_ci_measure_exited = True
                                self.emit(
                                    "process-exit",
                                    nodeid=context[0],
                                    pid=child.pid,
                                    started_at=context[1],
                                    returncode=child.returncode,
                                )

            return observed

        self.patch.setattr(subprocess.Popen, "__init__", start)
        for operation in ("wait", "poll", "communicate"):
            self.patch.setattr(subprocess.Popen, operation, watch(operation))

    def pytest_sessionstart(self):
        self.emit("worker-start", shard=self.shard, shard_count=self.shard_count)

    def pytest_collection_modifyitems(self, config, items):
        by_file = defaultdict(int)
        for item in items:
            by_file[item.nodeid.partition("::")[0]] += 1
        plan = shard_plan(by_file, self.shard_count)
        selected = []
        deselected = []
        for item in items:
            target = selected if plan[item.nodeid.partition("::")[0]] == self.shard else deselected
            target.append(item)
        if deselected:
            config.hook.pytest_deselected(items=deselected)
            items[:] = selected
        self.emit(
            "collection",
            files={path: count for path, count in sorted(by_file.items()) if plan[path] == self.shard},
        )

    def pytest_collectreport(self, report):
        if not report.passed and not self.is_controller:
            self.emit(
                "collection-outcome",
                nodeid=report.nodeid,
                outcome=report.outcome,
                **reason_fields(report.longreprtext),
            )

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item):
        self.active_case = item.nodeid
        try:
            yield
        finally:
            self.active_case = None

    def pytest_runtest_logreport(self, report):
        if self.is_controller:
            return
        stop = getattr(report, "stop", time.time())
        reason = report.longreprtext if not report.passed else ""
        self.emit(
            "case-phase",
            nodeid=report.nodeid,
            file=report.nodeid.partition("::")[0],
            phase=report.when,
            outcome=report.outcome,
            duration=report.duration,
            started_at=getattr(report, "start", stop - report.duration),
            finished_at=stop,
            timed_out=bool(re.search(r"Timeout(?:Error|Expired)?", reason, re.I)),
            **(reason_fields(reason.splitlines()[-1]) if report.skipped and reason else {}),
        )

    def pytest_sessionfinish(self, exitstatus):
        self.emit("worker-finish", exit_status=int(exitstatus))

    def pytest_unconfigure(self):
        self.patch.undo()
        self.stream.close()


def pytest_configure(config):
    config.pluginmanager.register(Measurements(config), "telemetry-measurements")


def clean_junit(source, destination):
    if not source.is_file():
        return False
    original = ET.parse(source).getroot()
    output = ET.Element("testsuites")
    for suite in original.iter("testsuite"):
        safe_suite = ET.SubElement(
            output,
            "testsuite",
            {key: value for key, value in suite.attrib.items()
             if key in {"name", "tests", "failures", "errors", "skipped", "time"}},
        )
        for case in suite.findall("testcase"):
            safe_case = ET.SubElement(
                safe_suite,
                "testcase",
                {key: value for key, value in case.attrib.items()
                 if key in {"name", "classname", "file", "line", "time"}},
            )
            for item in case:
                if item.tag == "skipped":
                    why = reason_fields(item.get("message", ""))
                    ET.SubElement(safe_case, "skipped", {"message": why["reason"], "reason_sha256": why["reason_sha256"]})
                elif item.tag in {"error", "failure"}:
                    ET.SubElement(safe_case, item.tag)
    ET.ElementTree(output).write(destination, encoding="utf-8", xml_declaration=True)
    return True


def summarize(directory, junit):
    directory.mkdir(parents=True, exist_ok=True)
    files = {}
    workers = defaultdict(dict)
    process_starts = set()
    process_exits = set()
    for source in sorted(directory.glob("events-*.jsonl")):
        for line in source.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                # An interrupted pytest process can leave a final partial line.
                continue
            event, worker = entry["event"], entry["worker"]
            if event in {"worker-start", "worker-finish"}:
                workers[worker][event] = entry
            elif event == "case-phase":
                key = (worker, entry["file"])
                timing = files.setdefault(
                    key,
                    {"worker": worker, "file": entry["file"], "started_at": entry["started_at"],
                     "finished_at": entry["finished_at"], "phase_seconds": 0.0, "timeouts": 0},
                )
                timing["started_at"] = min(timing["started_at"], entry["started_at"])
                timing["finished_at"] = max(timing["finished_at"], entry["finished_at"])
                timing["phase_seconds"] += entry["duration"]
                timing["timeouts"] += int(entry["timed_out"])
            elif event in {"process-start", "process-exit"}:
                identity = (worker, entry["pid"], entry["started_at"])
                (process_starts if event == "process-start" else process_exits).add(identity)
    summary = {
        "workers": dict(workers),
        "files": list(files.values()),
        "process_starts": len(process_starts),
        "observed_process_exits": len(process_exits),
        "processes_without_observed_exit": len(process_starts - process_exits),
        "junit_available": clean_junit(junit, directory / "junit.xml"),
    }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    summarize(Path(sys.argv[1]), Path(sys.argv[2]))
