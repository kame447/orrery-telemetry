# Project idle watch (design note)

> 日本語版: [idle-watch.md](idle-watch.md)

When no agent of a project is working, the dashboard notifies the running parent over ORRERY Mail. It is opt-in and off by default. It never resumes a parent. It is an aid; it does not guarantee the "parent hands out the next task when a child finishes" workflow.

## Findings

- **No "input box is empty" resume exists in this repository.** A search of `dashboard/`, `bin/`, `hooks/`, daemon and persistent-agent code found none. It lives outside (Laplance) and is not touched.
- **`act_state`** (`work` / `wait` / `ask`) is read from one tmux `capture-pane` per running session (`_agent_runtime`, `_parse_runtime`, cached 4.5 s) and served in `/api/agents`. `harness_activity.parse_activity` covers only dsh/Hermes. `None` means "could not tell", never idle. Rows carry no per-row timestamp; the payload has `ts`.
- **`project_key` is `null` on some rows** (a parent started outside the project, a name registered in several projects, ...). Membership: rows whose `project_key` equals the project; the configured parent (by name) must be one of them.
- **Canonical wake path:** an ORRERY Mail `send_message` to the parent (the mail watcher delivers it). Nothing types into tmux.

## Behavior

Each sample is one of: `busy` (any member `work`), `idle` (all `wait`), `blocked` (no `work`, at least one `ask`), `unknown`. Only `idle` and `blocked` can act, after `samples` consecutive samples spanning `seconds`.

The sample is `unknown`, and nothing is sent (fail-closed), when:

- the parent row is absent or not running (a stopped or retired parent is never resumed);
- the parent's row does not carry this project's `project_key` (another project, or `null` because the name is unregistered or registered in several projects);
- a member row is `running: false` (liveness unknown) or `retired_but_alive`;
- a Mail-registered row with `project_key: null` (e.g. a name in several projects) is anything but a running `wait`, since it may be a child of this project; tmux sessions not registered in ORRERY Mail are ignored;
- an `act_state` is missing or not work/wait/ask, the fetch failed, or `ts` is older than `stale` seconds or in the future.

Per class:

- `idle`: one Mail to the parent, sent from the identity of the parent's verified child that worked last. Verification re-reads the current registration and checks the child state's name, project, registered agent_id, program and parent, the runtime owner token, and tmux `PARENT_AGENT`. A missing or changed tmux session, pane or server generation, or disabled Mail on the sender before or after the roster recheck, also prevents sending. Right before sending it re-reads `/api/agents` and sends only if the same members are still `idle`. Subject and body say it is an automated dashboard notice, not written by the sending child, and list each agent's state and seconds in that state.
- Resends: only after a send that returned `ok`, while the same idle continues, every `resend_after` × 2^k (cap `resend_cap`), at most `max_resends` times. By default that is one send plus at most 3 resends. If the result is unknown (timeout etc.), rejected, no child verifies, the state changed before sending, or an exception occurred, nothing more is sent automatically.
- The send budget is restored only when a member is seen in `work`; `unknown` or `blocked` samples do not restore it.
- `blocked`: nothing is sent. One desktop notification (macOS `osascript`) and a log line per blocked interval.
- State is in memory; a dashboard restart re-judges from scratch.

## Configuration

`$AGENTSTACK_RUNTIME_DIR/idle-watch.json`; a missing file means disabled. It is read once when the dashboard starts; changes need a dashboard restart. It runs only in legacy mode, not in global or fresh mode.

Defaults: `samples` 3, `seconds` 60, `poll` 10, `stale` 30, `resend_after` 600, `max_resends` 3, `resend_cap` 3600. All values are integers in these ranges: `samples` 1–1000, `seconds` 0–86400, `poll` 1–3600, `stale` 1–3600, `resend_after` 1–86400, `max_resends` 0–10, `resend_cap` 1–86400. A project with an out-of-range, fractional, string, boolean or NaN value, or an empty `parent`, is disabled with a logged warning. If `projects` is not an object, the whole feature is disabled.

```json
{"projects": {"/abs/project": {"enabled": true, "parent": "ParentName"}}}
```

No identity is created.

## Limitations

- If the parent has stopped, nothing happens; a person resumes the parent.
- It never fires when the parent is not registered in this project, or when the parent's name is also registered in another project.
- The decision depends on `act_state` read from the tmux screen; a project with an agent whose screen cannot be classified never fires.
- State transitions and the send call are tested with Mail mocked; real Mail delivery has not been verified.

## Dry run

From a source checkout (the installer does not copy this tool): `bin/agentstack-idle-watch --project KEY --parent NAME [--samples N --seconds T --poll S --iterations K]` samples the live `/api/agents`, logs the class and per-agent states, and prints what it would send. It never sends or resumes. Out-of-range values are rejected.

## Experiment: generic declared waits (#1080)

Opt in with "wait_policy": "declared" on an enabled project. This replaces
automatic Mail and approval notices for that project with overdue declared-wait
notices. The existing tick observes the local roster and SQLite registry only;
there is no external polling, additional timer or agent input.

The normal installer ships agentstack-declared-wait; it also runs from a checkout. Use --project and begin
(--agent, --reason, --ttl), status, or close (--agent, --ticket). The waiting
agent checks its task itself and closes the exact ticket. Never include secrets
in a reason. Retries do not extend the deadline; records bind to the current
session revision. An overdue wait is claimed durably before a single human
notice. The CLI and dashboard log show reasons.

Same-OS-user local CLI for project scope and instance scope in the legacy runtime.
Automatic fresh/global monitoring, mobile/native Cockpit display and live
delivery are outside this experiment.

CLI registration requires an explicitly enabled declared-wait project.
Incomplete, stale, future-dated, wrong-scope or ambiguous rosters are
rejected. Closing an exact ticket does not query the dashboard. A single
roster index is used per observation rather than one scan per declaration.

### Instance-scope declarations

Explicitly opt in using the connected Mail instance ID. The selected instance's
human-only policy replaces legacy project auto-wakes on that dashboard.

    {"instances":{"12345678-1234-1234-1234-1234567890ab":{"enabled":true,"wait_policy":"declared","poll":10,"stale":30}}}

    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab begin --agent-id 7 --reason "CI" --ttl 600
    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab status
    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab close --agent-id 7 --ticket <ticket>

Records bind to the Mail instance ID, Mail agent ID and current session revision,
never to the agent's name. An observed, running row with a known activity state
is required. Wrong instances, duplicate IDs, retired agents, external MCP nodes,
unknown activity and stale sessions cannot notify. Instance records use a
separate SQLite file. There is still one roster read per existing watcher tick.
Hyphenated and compact instance IDs are equivalent; specifying both in the
configuration disables that instance.

### Fresh-runtime manual check

Automatic fresh monitoring remains disabled. A checkout-only CLI uses an
existing protected fresh context to register, list, close and explicitly check
a declaration. Put an idle-watch.json with the same instances format in the
fresh instance's private root to opt in. No legacy runtime or registry is used.

    bin/agentstack-fresh-declared-wait --context <protected-context.json> begin --agent-id 7 --reason "CI" --ttl 600
    bin/agentstack-fresh-declared-wait --context <protected-context.json> status
    bin/agentstack-fresh-declared-wait --context <protected-context.json> check --agent-id 7
    bin/agentstack-fresh-declared-wait --context <protected-context.json> close --agent-id 7 --ticket <ticket>

Registration and status use current launch identity, not inferred activity.
Check observes only the requested overdue, unreported declaration, using the
existing authenticated Targets path and rechecking the launch and pane.
It returns no raw pane content. Changed identity, timeout, missing evidence,
or work cannot report a wait. Unrecognized UI layouts remain unknown.
One confirmed overdue wait is reported to the local caller at most once.

No new HTTP endpoint, timer, extra capture in the ordinary roster, Mail,
key input, or automatic OS notification. This is not unattended monitoring.

### Direct local Deck display

An enabled declared-wait scope adds a DECLARED WAIT / WAIT OVERDUE badge and
deadline to current waiting cards in the direct loopback Deck. Set
"display_reason": true explicitly to display reason text. The default never
returns reason text. Only the opted-in same-origin direct local Deck receives
a short-lived projection of existing watcher observations, not ordinary roster,
peer snapshot, mobile or MCP responses. This adds no browser polling, database
read or pane capture. Changes appear on the next watcher tick; stale or changed
sessions and working rows never receive the badge. Do not put secrets in reasons.
The UI is read-only; use the CLI for registration and close. Fresh GUI is excluded.
