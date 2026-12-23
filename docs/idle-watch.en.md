# Project idle watch (design note)

> 日本語版: [idle-watch.md](idle-watch.md)

When no agent of a project is working, the dashboard notifies the running parent over ORRERY Mail. It is opt-in and off by default. It never resumes a parent. It is an aid; it does not guarantee the "parent hands out the next task when a child finishes" workflow.

## Findings

- **No "input box is empty" resume exists in this repository.** A search of `dashboard/`, `bin/`, `hooks/`, daemon and persistent-agent code found none. It lives outside (Laplance) and is not touched.
- **`act_state`** (`work` / `wait` / `ask`) is read from one tmux `capture-pane` per running session (`_agent_runtime`, `_parse_runtime`, cached 4.5 s) and served in `/api/agents`. `harness_activity.parse_activity` covers only dsh/Hermes. `None` means "could not tell", never idle. Rows carry no per-row timestamp; the payload has `ts`.
- **`project_key` is `null` on some rows** (a parent started outside the project, a name registered in several projects, ...). Membership: rows whose `project_key` equals the project; the configured parent (by name) must be one of them.
- **Canonical wake path:** an ORRERY Mail `send_message` to the parent (the mail watcher delivers it). Nothing types into tmux.

## Behavior

Each sample is one of: `busy` (any member `work`), `idle` (all `wait`), `background` (all `wait`, at least one member with a background shell), `blocked` (no `work`, at least one `ask`), `unknown`. Only `idle` and `blocked` can act, after `samples` consecutive samples spanning `seconds`.

The sample is `unknown`, and nothing is sent (fail-closed), when:

- the parent row is absent or not running (a stopped or retired parent is never resumed);
- the parent's row does not carry this project's `project_key` (another project, or `null` because the name is unregistered or registered in several projects);
- a member row is `running: false` (liveness unknown) or `retired_but_alive`;
- a Mail-registered row with `project_key: null` (e.g. a name in several projects) is anything but a running `wait`, since it may be a child of this project; tmux sessions not registered in ORRERY Mail are ignored;
- an `act_state` is missing or not work/wait/ask, the fetch failed, or `ts` is older than `stale` seconds or in the future.

Per class in the previous `wait_policy: legacy` mode:

- `idle`: one Mail to the parent, sent from the identity of the parent's verified child that worked last. Verification re-reads the current registration and checks the child state's name, project, registered agent_id, program and parent, the runtime owner token, and tmux `PARENT_AGENT`. A missing or changed tmux session, pane or server generation, or disabled Mail on the sender before or after the roster recheck, also prevents sending. Right before sending it re-reads `/api/agents` and sends only if the same members are still `idle`. Subject and body say it is an automated dashboard notice, not written by the sending child, and list each agent's state and seconds in that state.
- Resends: only after a send that returned `ok`, while the same idle continues, every `resend_after` × 2^k (cap `resend_cap`), at most `max_resends` times. By default that is one send plus at most 3 resends. If the result is unknown (timeout etc.), rejected, no child verifies, the state changed before sending, or an exception occurred, nothing more is sent automatically.
- The send budget is restored only when a member is seen in `work`; `unknown` or `blocked` samples do not restore it.
- `blocked`: nothing is sent. One desktop notification (macOS `osascript`) and a log line per blocked interval.
- State is in memory; a dashboard restart re-judges from scratch.

## Configuration

`$AGENTSTACK_RUNTIME_DIR/idle-watch.json`; a missing file means disabled. It is read once when the dashboard starts; changes need a dashboard restart. It runs only in legacy mode, not in global or fresh mode.

Defaults: `samples` 3, `seconds` 60, `poll` 10, `stale` 30, `resend_after` 600, `max_resends` 3, `resend_cap` 3600, `unknown_seconds` 900. All values are integers in these ranges: `samples` 1–1000, `seconds` 0–86400, `poll` 1–3600, `stale` 1–3600, `resend_after` 1–86400, `max_resends` 0–10, `resend_cap` 1–86400, `unknown_seconds` 60–86400. A project with an out-of-range, fractional, string, boolean or NaN value, or an empty `parent`, is disabled with a logged warning. If `projects` is not an object, the whole feature is disabled.

```json
{"projects": {"/abs/project": {"enabled": true, "parent": "ParentName"}}}
```

No identity is created.

## Declared CI waiting (opt-in)

A project configured with `wait_policy: "declared_ci"` does not mail its parent merely because every member is waiting.

```json
{"projects": {"/abs/project": {
  "enabled": true, "parent": "ParentName",
  "wait_policy": "declared_ci", "seconds": 180, "samples": 3,
  "unknown_seconds": 900, "max_resends": 0
}}}
```

The running parent or same-OS-user operator declares an exact GitHub Actions wait. The local CLI checks the legacy project-scope live Mail-linked parent and binds the record to its current `session_action_revision`. It uses the parent's environment by default, or explicit `--project KEY --parent NAME`. It introduces no new MCP permission.

```bash
agentstack-idle-wait ci --run OWNER/REPO:RUN_ID:HEAD_SHA:ATTEMPT --ttl 21600
agentstack-idle-wait show
agentstack-idle-wait clear --ticket TICKET
agentstack-idle-wait done
```

- Repeat `--run` for up to four exact attempts. The ID, 40-character head SHA and attempt are mandatory. Only those GitHub.com attempts are read via `gh api` GET, using the dashboard's existing CLI authentication where required. Results are cached for 60 seconds.
- After the ordinary all-idle threshold, Mail is sent through the existing verified sender only when all declared attempts are terminal. Success, failure and cancellation are distinct outcomes.
- Missing, expired, mismatched or unavailable conditions never cause agent Mail. After an uninterrupted `unknown_seconds` (60–86400, default 900), a human-only notice is emitted once (macOS desktop notification; log on other supported Unix systems). Approval waits retain their existing human notice.
- Explicit `done` suppresses notifications during the lease. TTL is 60–86400 seconds, default 21600. An identical declaration neither extends the lease nor rearms delivery; inspect and clear its exact ticket before redeclaring an expired identical condition or changing assignments.
- An owner-private SQLite ledger claims each ticket before Mail. Uncertain delivery or dashboard restart cannot automatically resend that declaration. A crash after claiming may miss a notification; this is not exactly-once delivery. The roster, parent generation and saved policy are rechecked before sending.
- `max_resends` must be zero (also the default in this mode). Notifications do not authorize spawning, merging or rerunning CI. The parent must clear old declarations when the assignment changes; assignment changes are not detected automatically. Other machines, quota waits and non-GitHub CI are not implemented.

## Limitations

- While a member's Claude Code footer shows a background shell, the project is not `idle`, so there is no ordinary notice or resend. Sixty minutes (or `seconds`, when that is longer) after this state is first seen with no work since, the parent gets one Mail and the local user one notification (the local user only under `declared_ci`), naming each member and its shell count. Observed work restarts the hour; a changing shell count or an unreadable sample in between does not. It cannot be shorter than an hour. Background work of Codex and other harnesses is not counted.
- If the parent has stopped, nothing happens; a person resumes the parent.
- It never fires when the parent is not registered in this project, or when the parent's name is also registered in another project.
- The decision depends on `act_state` read from the tmux screen; a project with an agent whose screen cannot be classified never fires.
- State transitions and the send call are tested with Mail mocked; real Mail delivery has not been verified.

## Dry run

From a source checkout (the installer does not copy this tool): `bin/agentstack-idle-watch --project KEY --parent NAME [--samples N --seconds T --poll S --iterations K]` samples the live `/api/agents`, logs the class and per-agent states, and prints what it would send. It never sends or resumes. Out-of-range values are rejected. Add `--wait-policy declared_ci --runtime-dir PATH` to inspect declared waiting without claiming a ticket or sending Mail.
