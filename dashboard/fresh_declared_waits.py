"""Explicit fresh-runtime wait check; no HTTP route, timer, or agent input.

The operator supplies a protected existing fresh context. A roster is obtained
via the fresh backend (never a legacy lookup). Only the requested, overdue
declaration may cause one authenticated visible-pane observation.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from dashboard import declared_waits as dw, harness_activity, idle_watch, terminal_state


def classify(text, provider):
    """Conservative display-only classification; unknown never means waiting."""
    if provider in ("dsh", "hermes"):
        return harness_activity.parse_activity(text, provider)
    if provider not in ("claude", "codex") or not isinstance(text, str):
        return None
    normalized = terminal_state.normalize(text)
    # A bare glyph in output is not sufficient for the fresh pilot.
    # Use the existing stricter compact admission, but do not issue /compact.
    if provider == "codex":
        rows = normalized.splitlines()
        fenced = terminal_state.pane_fenced_rows(rows)
        for index in range(len(rows) - 1, max(-1, len(rows) - 41), -1):
            prompt = re.fullmatch(r"[›»](?:\s+(.*))?", rows[index].rstrip())
            if not prompt or index in fenced:
                continue
            suffix = rows[index + 1:]
            top = rows[index - 1].rstrip() if index else ""
            frame = 0
            if suffix and re.fullmatch(r"─{8,}", top) and suffix[0].rstrip() == top:
                suffix = suffix[1:]
                frame = len(top)
            footer = terminal_state.codex_composer_footer(suffix, prompt[1], frame_width=frame)
            if not footer or footer.model is None:
                return None
            # Do not reuse an earlier › prompt when the current » contains
            # a draft. Only the verified current prompt can support waiting.
            if (prompt[1] or "") not in ("", "Ask Codex to do anything"):
                return None
            state = terminal_state.activity(normalized)
            if state == "work":
                return "work"
            if state != "wait":
                return None
            # A clipped or queued native status can be ambiguous even when
            # the older parser finds no elapsed/interrupt control.
            prior = rows[max(0, index - 30):index]
            if any(re.match(r"\s*[•◦▌●]", line) or
                   "Waiting for startup" in line for line in (*prior, *suffix)):
                return None
            return "wait"
        return None
    if provider == "claude" and not any(
            re.fullmatch(r"\s*\[(?:Opus|Sonnet|Haiku) \d+(?:\.\d+)?\]\s*\|\s*5h\s+\d+%\s+left\s*\|\s*7d\s+\d+%\s+left\s*", line)
            or re.fullmatch(r"\s*[^|\n]+ \| [^|\n]+ \| ctx: \d+% used\s*", line)
            or line.strip() == "⏸ manual mode on · ? for shortcuts · ← for agents"
            for line in normalized.splitlines()[-4:]):
        return None
    readiness = terminal_state.compact_readiness(normalized, provider)
    if readiness["state"] == "idle" and readiness["input_empty"] is True:
        return "wait"
    if readiness["state"] == "work":
        return "work"
    return None


class Service:
    """Same-OS-user local, explicit check. Fresh registry never inherits legacy."""
    def __init__(self, backend, observe, *, clock=time.time, monotonic=time.monotonic):
        self.backend, self.observe = backend, observe
        self.clock, self.monotonic = clock, monotonic
        context, _ = backend.client._load()
        if context.get("server_mode") != "fresh":
            raise ValueError("fresh context required")
        self.root = Path(context["root"])
        self.raw_instance = context["mail_instance_id"]
        self.instance = dw.instance_id(self.raw_instance)
        if self.instance is None:
            raise ValueError("invalid fresh instance")
        self.registry = dw.Registry(self.root, fresh=True)

    def config(self):
        # This is the protected fresh instance's own directory, not RUNTIME_DIR.
        return idle_watch.load_instance_config(self.root / "idle-watch.json").get(self.instance, {})

    def require_opt_in(self):
        if self.config().get("wait_policy") != "declared":
            raise ValueError("fresh instance has not opted in to declared waits")

    async def rows(self):
        start = self.monotonic()
        payload = await self.backend.roster()
        duration = self.monotonic() - start
        if not isinstance(payload, dict):
            raise ValueError("fresh roster unavailable")
        rows = payload.get("agents")
        if (dw.instance_id(payload.get("mail_instance_id")) != self.instance
                or payload.get("observation_truncated") or payload.get("truncated")
                or payload.get("degraded") or payload.get("error")
                or payload.get("ok") is False or not isinstance(rows, list)
                or any(not isinstance(r, dict) for r in rows)
                or not 0 <= duration < 5):
            raise ValueError("fresh roster unavailable")
        # Account for the duration of the entire roster read, conservatively.
        elapsed = round(duration * 1000)
        result = []
        for row in rows:
            observation = row.get("observation")
            if (isinstance(observation, dict) and type(observation.get("age_ms")) is int
                    and observation["age_ms"] >= 0):
                row = {**row, "observation": {**observation,
                                             "age_ms": observation["age_ms"] + elapsed}}
            result.append(row)
        return result

    async def begin(self, agent, reason, ttl):
        self.require_opt_in()
        revision = dw.live_revision(await self.rows(), self.instance, agent, fresh=True)
        if revision is None:
            raise ValueError("no unique observed fresh launch")
        return self.registry.begin(self.instance, agent, revision, reason, ttl, self.clock())

    async def status(self):
        return self.registry.current(self.instance, await self.rows(), self.clock())

    def close(self, agent, ticket):
        self.backend.client._load()
        return self.registry.close(self.instance, agent, ticket)

    async def check(self, agent):
        self.require_opt_in()
        records = await self.status()
        record = next((r for r in records if r["agent"] == agent), None)
        if record is None:
            return {"state": "unobserved", "notice": False}
        if not record["overdue"] or record["notified"]:
            return {"state": "already_reported" if record["notified"] else "pending",
                    "notice": False}
        # Exactly one target, selected by stable ID and the recorded revision.
        deadline = self.monotonic() + 5
        state = await self.observe({"mail_instance_id": self.raw_instance,
                                    "mail_agent_id": int(agent)}, record["revision"],
                                   classify, deadline=deadline)
        if self.monotonic() >= deadline:
            return {"state": "unknown", "notice": False}
        if state != "wait":
            return {"state": "work" if state == "work" else "unknown", "notice": False}
        # An opt-out or close/replacement during observation cannot report.
        self.require_opt_in()
        if not self.registry.claim_overdue(record, self.clock()):
            return {"state": "changed", "notice": False}
        return {"state": "overdue_wait", "notice": True,
                "mail_agent_id": int(agent), "reason": record["reason"],
                "deadline": record["deadline"]}
