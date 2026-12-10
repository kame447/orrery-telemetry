# Google Antigravity / Gemini provider

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md).

<a id="gemini-consumer-terms"></a><a id="bundled-skills"></a><a id="mail-mcp-and-instructions"></a><a id="current-turn-input-proof"></a><a id="dashboard-new-agent"></a>
<a id="prerequisites"></a><a id="set-up-gemini-in-orrery"></a><a id="show-account-quota-in-usage-left"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>

## Projectless fresh runtime (fork)

The fork connects `program=antigravity` to fresh owner registration, parent relationships, absolute-path reservations and native launch evidence. Legacy runtime keeps its existing route. Fresh NEW AGENT supports standalone and parented tasks with explicit resources. Prepare the working directory first; fresh does not create a git worktree automatically. The overall cutover requirements remain in the [fresh migration guide](fresh-global-update.en.md).

Fresh uses the official `agy --input-format stream-json --output-format stream-json` interface and keeps the conversation open for subsequent Mail instructions. A TTY also accepts line-oriented input and `/exit`. This is a stream interface rather than the native full-screen TUI. Resume verifies the saved owner and native conversation ID without replaying the original task. Native transcript rendering in Cockpit remains outside this change.

A small launch-specific folder is passed with `--add-dir`. Its `.agents/hooks.json` and `.agents/mcp_config.json` provide the reservation guard and a uniquely named fresh Mail server. The user's HOME, login, permissions and existing workspace configuration are unchanged. Hooks and MCP definitions are not supplied through `--settings`. Owner credential values never enter prompts, argv or MCP configuration, and the entry does not fall back to legacy project keys or Mail credentials.

The first turn is initialization only. The real CLI init and a real hook must agree on the conversation ID, owner, instance and current launch, followed by a nonempty successful response, before the task is sent. A new conversation requires SessionStart; resuming the same conversation requires PreInvocation from the current launch. If resume also restores hooks from earlier workspaces, their origin, conversation and confirmed termination are checked. Only a hook from the current launch can establish its initialization evidence. Missing hook evidence stops the launch before task delivery. The guard uses the native `decision=deny` response and an internal deadline shorter than the native hook timeout. It checks `Path` for `write_file`/`edit_file` and `TargetFile` for the earlier `write_to_file`/`replace_file_content`/`multi_replace_file_content` tools. Missing or mixed target selectors are refused without falling back to another key. Hook configuration is stored per launch; load an update through a new launch or explicit resume. The dedicated `notebook_edit` and `sed_file` tools are refused until their target-path contracts are verified. Native permissions are not broadened; denied headless MCP operations are not reported as successful work.

A protected private socket wakes the runner, which reads its authenticated pending notifications and submits a subsequent stream turn. Submission, notification handoff, read, ACK and completed work remain separate facts. Notification handoff does not mark a message read or acknowledged. A wake received while busy is reconsidered after the current turn.

### Shutdown and declared reservations

A separate supervisor is the direct parent of the native CLI. It verifies PID, birth time, UID and process group and publishes the launch record before releasing a private execution gate. Losing the runner's private lifetime channel starts cleanup. Inconclusive observation retains the unreaped direct child as an identity anchor; a runner timeout does not force-kill the supervisor. Persistent ambiguity requires investigation. The runner still handles SIGINT, SIGTERM and SIGHUP through normal shutdown.

Native process-group termination and termination of every descendant are separate facts. A child that calls setsid and forks can already have been reparented before a later process snapshot. The guardian acknowledgement, supervisor cleanup receipt and `native-ended.json` prove cleanup of the recorded group; they do not prove that arbitrary detached work stopped.

| Shutdown state | Declared reservations |
| --- | --- |
| A new launch provably never started native code | Automatically release only the exact owned row IDs pinned before launch |
| Native code started and normal group-closure evidence exists | Retain reservations until the operator confirms detached work stopped and explicitly releases them |
| A non-started resume, guard loss, missing/invalid receipt or observed group escape | Do not automatically release or turn group emptiness into normal closure |

The ordinary reservation expiry still applies; this change does not extend leases indefinitely. An authenticated pre-launch check captures the bounded set of active owned rows whose paths exactly match the task. A later release-and-reacquire by the same actor creates different IDs and is not released. Another actor's rows are never selected by path. Renewal of the same row is not a new generation. Empty snapshots release nothing; missing, malformed or truncated snapshots are refused.

After normal closure of a started native group, `launch/runs/<launch-id>/antigravity/reservation-hold.json` records the reason, `termination_scope=recorded-native-process-group`, exact IDs, owner context/intent/task digests and a stable manual request ID. The terminal prints its location. `retained-at-exit` is historical evidence, not a claim that those leases remain active after an explicit release or expiry.

After checking that detached background work has stopped, the operator explicitly runs the following with the real context, repository and launch ID. This command does not discover or terminate arbitrary descendants.

```sh
python -P -m agentstack_mail.fresh_client release-native-reservations \
  --context /absolute/client/context.json \
  --wrapper-root /absolute/orrery-telemetry \
  --launch-id LAUNCH_ID \
  --confirm-descendants-stopped
```

The command revalidates the current launch, authenticated owner, context/intent/task, closure evidence and pinned IDs before calling the regular `release_reservations` operation. It refuses stale launches and changed records. An uncertain result is never automatically retried. A later explicit invocation uses the same saved request ID, without selecting paths again or inventing another request. It neither closes an unknown run nor fabricates a supervisor cleanup receipt.

`resolve-ended` still requires the original cleanup receipt for a native-started run. Safe closure after owner/guardian loss without that receipt remains unimplemented at this stage. Do not guess a process target or rewrite evidence to pretend recovery succeeded. Other processes, existing services and legacy Mail are not stopped. Distinguish real CLI acceptance from synthetic-provider regression tests.
