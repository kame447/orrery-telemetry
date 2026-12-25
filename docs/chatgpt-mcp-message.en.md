# Sending instructions from ChatGPT to an existing agent

> 日本語: [chatgpt-mcp-message.md](chatgpt-mcp-message.md)

This adds tools to the [MCP connection for ChatGPT](chatgpt-mcp.en.md) that send an additional instruction to a running ORRERY agent **through ORRERY Mail**. It is **off by default**. It works only after the operator creates a dedicated sender on the Mac and explicitly allows the recipients.

## How it works

```text
ChatGPT ─ Secure MCP Tunnel ─ orrery-chatgpt-mcp (127.0.0.1)
                                  │ orrery_message_preview / commit / status
                                  ▼
                       DaemonRuntime (owner credential of the dedicated "orrery-daemon" sender)
                                  │ canonical send_message (allowed recipients only)
                                  ▼
                       ORRERY Mail ─▶ the recipient agent's inbox
```

- **The sender is a dedicated Mail identity.** It is the `program=orrery-daemon` registration the operator creates with `agentstack-daemon create --operator` ([deterministic daemons](daemon-agents.en.md)). The gateway never borrows an existing agent's owner token, never claims another sender name, never types into tmux and never touches the Mail database.
- **The recipient allowlist is the `peers` list of the daemon profile (`orrery-daemon-binding-v2`)**: 1–16 name / numeric Mail ID pairs in fixed mode. The operator may instead explicitly choose the running-agent policy below. ChatGPT cannot change either policy.
- **What is checked.** Right before every send, `DaemonRuntime` checks the Mail instance UUID over both the management socket and HTTP, the sender's own row, credential fingerprint and generation and `program`, and the recipient's numeric ID, project and retirement. The gateway also checks that the recipient's ID, program, project ID and registration time, and the sender and instance, are what the preview showed. A recycled name, the same name in another project, a retired agent or a missing agent is refused without sending.
- **Limits of those checks.** They run just before the send request and are not part of Mail's delivery transaction. They detect only changes already present at the last check, for every field (numeric ID, project, retirement, program, registration time). A change between the last check and the send, including the recipient re-registering with its own owner token under another program, is not prevented. Binding that is atomic with delivery would need a check inside Mail's own delivery transaction.
- **Body checks.** A body or subject with control characters (C0/C1), bidirectional overrides, zero-width or other invisible format characters, tag characters, private-use characters or line/paragraph separators is refused at preview. Mail rewrites Markdown image references `![..](..)` (and reads the files they name), and the sender path cannot set importance, so image references are refused and importance is always `normal`. The subject and body ChatGPT shows are the subject and body that reach the inbox (checked end to end).

## Tools

| Tool | Kind | What it does |
| --- | --- | --- |
| `orrery_message_preview` | prepare | Returns recipient, subject, full body, sender, Mail IDs and `content_sha256`. Sends nothing |
| `orrery_message_commit` | write | Sends once, only with `preview_id`, `idempotency_key` and `content_sha256`. It is `accepted` only when Mail's receipt (message ID, sender, recipient, project, thread, subject) matches |
| `orrery_message_status` | reconcile | The recorded outcome (accepted / rejected / unknown) and read / ACK in Mail; updates the local ledger when verified receipt evidence is found |

`orrery_status` lists the fixed allowed recipients, or the running candidates under the running-agents policy (`message_recipient_policy` names which), in `capabilities.message_recipients`. These are configured or observed names, not proof of a current Mail identity; preview and commit still verify the identity. `message_recipient_profile` distinguishes disabled, unavailable and missing-scope configurations. `server_tool_names` and `scope_authorized_tool_names` distinguish server discovery from connection scopes. If ChatGPT exposes fewer tools, its connection must refresh discovery too.

With legacy Mail in instance scope, `orrery_get_agent` accepts the `mail_instance_id` and `mail_agent_id` pair returned by `orrery_list_agents`. Unobserved running state remains unknown (null). This is read support, not automatic migration of the old sender profile. While `instance_message_supported` is false, the authenticated instance-mode sending contract is not implemented.

`orrery_message_status` does not resend a message or change the recipient's read/ACK state. Its MCP `readOnlyHint` is false because reconciling an unknown outcome can update the local ledger.

The message arrives as follows, so the recipient can see where the instruction came from:

```text
<the instruction confirmed in ChatGPT>

---
Sent by the operator from ChatGPT through orrery-chatgpt-mcp as <sender>. orrery-mcp-ref: <16-hex reference>
```

The subject is `[ChatGPT] <subject>` and the thread is `orrery-mcp-<reference>`.

## The confirmation boundary (using it from a phone)

With the default `ORRERY_MCP_MESSAGE_APPROVAL=chat` you do not have to go back to the Mac each time. The boundary is the combination of:

1. Only recipients admitted by the operator-selected profile policy.
2. A commit needs the preview's `content_sha256`, so nothing other than the preview ChatGPT showed can be sent. `orrery_message_commit` carries `destructiveHint: true`, so ChatGPT asks the user before running it.
3. An hourly cap (default 20, `ORRERY_MCP_MESSAGE_MAX_PER_HOUR`).
4. A send audit file, `message-audit.jsonl` (0600, no bodies).
5. Emergency stop: put a file at the profile's `pause_path` and later sends are refused.

To approve every message on the Mac, set `ORRERY_MCP_MESSAGE_APPROVAL=local`. The preview then returns an approval code, and `orrery-chatgpt-mcp approve <code>` shows the recipient, subject and full body (control characters escaped). The approval is bound to that preview and to the hash of that body.

## No duplicate sends

- Committing again with the same `idempotency_key` returns the recorded outcome and does not send again. One key cannot be used for a different message, and one preview can be sent under one key only. Key records never expire (they stay as long as the state directory does).
- The record, `message-ledger.json` (0600, no bodies), survives restarts and is serialised by a file lock across processes sharing the state directory. The sender profile lock is exclusive, so two sends never run at once.
- Previews live in memory only. After a gateway restart, preview again (a safe failure).
- If the answer is lost after the send request went out, or Mail's receipt is not the expected one, the outcome is recorded as **unknown**: it is not reported as success and it is never resent automatically. Only an explicit Mail refusal before storing (a file reservation conflict) is `rejected`.
- `orrery_message_status` looks in the dashboard's Mail view (`/api/edge-messages`) for a row with the sender and recipient names and exactly this message's thread, subject and whole body (which contains a random reference). A quotation does not match. An exact copy can, however, exist in another Mail store (a restore or clone), so the record becomes `accepted` only when the row also names this sender profile's Mail instance UUID and the sender's and recipient's numeric IDs. Starting with API 41, the legacy dashboard returns these three fields when the database has valid instance metadata, allowing read/ACK to be matched to the same row. An older dashboard or a database without instance metadata still yields `copy_seen_identity_unverified` (read / ACK also unverified) and leaves unknown records unchanged. Matching names alone or inventing missing identity fields cannot establish success.
- If Mail's receipt shows a stored body that differs from the confirmed one, the answer is `delivered_with_changes` (do not send again).
- If only the local record write fails after a send, the answer is `outcome_unrecorded` (do not send again). A send record that has not finished after 2 minutes is shown as unknown (`dispatch-unfinished`).

## What the states mean

| State | Meaning |
| --- | --- |
| `accepted` | Mail accepted the message into the recipient's inbox (with the Mail message ID) |
| `read` / `acknowledged` | The recipient marked it read / acknowledged it in Mail (when the dashboard can see it) |
| `terminal_delivery` | The record of typing the notice into the recipient's terminal: `shown` (submission confirmed), `no_session` (no terminal for the recipient), `unconfirmed` (not confirmed to have appeared) or `unknown` (no record). It is separate from read/ACK, and `unknown` does not mean undelivered ([details](api.en.md#get-apimailterminal-delivery)) |
| `rejected` | Not sent (with a reason code) |
| `unknown` | It is not known whether it was sent. Do not send again |

**This gateway cannot tell whether the agent has started or finished acting on the instruction.** Mail acceptance and read state are separate from the agent's TUI turn (general TUI input is Issue #32).

## Setting it up on the Mac (the operator does this)

1. Create the sender. This registers a new identity in the live Mail, so the operator runs it personally (do not have an agent run it):

   ```bash
   <Mail's Python> <ORRERY>/bin/agentstack-daemon create \
     --connection <connection file> --project-key <project> \
     --name ChatRelay --journal <journal> --operator
   ```

   See [deterministic daemons](daemon-agents.en.md) for the connection file and profile format.
2. In the profile (0600), list under `peers` the agents that may receive instructions, by name and numeric Mail ID taken from a canonical whois answer. `agentstack-daemon inspect --profile <profile>` verifies it.
3. Set the gateway environment and start it:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ORRERY_MCP_ENABLE_MESSAGE` | unset (off) | `1` turns it on |
| `ORRERY_MCP_MESSAGE_PROFILE` | none | Absolute path of the sender profile (required when on; setting it while off refuses to start) |
| `ORRERY_MCP_MESSAGE_APPROVAL` | `chat` | `chat` or `local` |
| `ORRERY_MCP_MESSAGE_MAX_PER_HOUR` | `20` | 1–200 |
| `ORRERY_MCP_MESSAGE_HELPER_ROOT` | the running checkout | The ORRERY checkout that provides `DaemonRuntime` (owned by you, not group/other writable) |

The gateway's Python does not need SQLAlchemy: the management-socket constants moved to `agentstack_mail.enrollment_protocol`.

Before importing from `ORRERY_MCP_MESSAGE_HELPER_ROOT`, the gateway checks all of the following: no directory above the checkout is writable by others (a root-owned sticky directory is fine); every directory and file in `integrations/codex_app/src` and `packages/agentstack_mail/src` is owned by you or root, not group/other writable, and not a symlink; both packages resolve to those locations; and no same-named package from elsewhere is already loaded. Otherwise it refuses without running anything.

### Optional automatic access to all running agents

Back up the dedicated sender profile; the operator sets `recipient_policy` to `"running_agents"` and `peers` to an empty array once. Keep every other field, connection, credential, approval mode and rate cap unchanged. This profile is for ChatGPT MCP only. Do not combine it with a fixed peer list or `--auto-register-spawned 1`.

Status lists running, Mail-linked candidates, independently of launch route and the fixed list size; stopped, retired, unobserved and ambiguous rows are excluded. Preview and commit authenticate the selected canonical Mail identity, numeric ID, program, registration time, instance and project. Where the Dashboard returns Mail IDs and instance IDs, they must match too. Legacy dashboards combine name/program runtime observations with canonical Mail identity checks. The existing race between the final check and delivery remains. No periodic polling, per-agent profile mutation or automatic broadcast is performed. Per-message approval remains unchanged.

### Logs

The gateway's records (ledger, audit, log) contain no bodies. ORRERY Mail's own tool log (on by default) records the arguments and results of every `send_message`, not only these, including the body.

**Bodies stay out of Mail's log only when both of these hold:** (1) Mail runs a version with this change (earlier versions printed the Git commit panel, which contains the body, to stderr even with tool logging off; this PR stops that output), and (2) Mail runs with `AGENTSTACK_MAIL_TOOLS_LOG_ENABLED=false`. That combination is checked end to end against an isolated Mail. The live Mail keeps the earlier version until Mail is updated.

### Explicit opt-in for the launchd service

`orrery-chatgpt-mcp service install` still leaves messaging OFF by default. The operator must personally create the sender identity and its private v2 daemon profile with explicitly authorized recipients. Only then can the operator opt in on the Mac with:

```bash
<ORRERY>/bin/orrery-chatgpt-mcp service install \
  --source-commit "$(git -C <ORRERY> rev-parse HEAD)" \
  --message-profile <absolute-path-to-operator-approved-0600-profile> \
  --message-helper-from <absolute-path-to-ORRERY-checkout> \
  --message-approval chat --message-max-per-hour 20
<ORRERY>/bin/orrery-chatgpt-mcp service status
```

Before opting in, verify the updated ORRERY Mail is running with `AGENTSTACK_MAIL_TOOLS_LOG_ENABLED=false` actually applied. This command does not change Mail logging. Reinstalling without the message options disables messaging again. To use new-agent launches too, include `--spawn-dirs` and any required `--spawn-approval` in the same command; see [enabling launches in the service](chatgpt-mcp.en.md#enabling-launches-in-the-service). Messaging opt-in alone does not enable launches.

When reinstalling with both message opt-in flags, omitted `--message-approval` and `--message-max-per-hour` values retain the currently enabled service's approval mode and rate limit. Relaxing `local` to `chat` or raising the cap requires an explicit new value. First-time opt-in still defaults to `chat` and 20/hour; omitting all message flags still turns messaging off. A previous gateway release may be started with messaging disabled, but it cannot be enabled for messaging unless it supports the verified helper.

The service pins a separately content-addressed, immutable copy of the canonical helper's two Python packages and the canonical wait primitive. It checks the exact layout, digest, owner and read-only permissions before importing anything from the helper, and never executes the changing checkout. The gateway itself remains pinned independently. The external owner-approved profile is 0600; no credentials or message bodies enter the launchd plist.

`--message-approval chat` avoids returning to the Mac per message, but relies on ChatGPT's confirmation. Secure MCP Tunnel and a ChatGPT account that supports write MCP tools are still necessary and are NOT configured here. Mail acceptance is not evidence that the receiving TUI started a turn. The recipient verification/send race documented above remains.

## Tests

- `integrations/chatgpt_mcp/tests/test_chatgpt_gateway_message.py`: contract tests with a fake sender (off by default, body checks, recipient changes, digest mismatch, key reuse, reconciling an unknown outcome, hourly cap, restart, concurrent commits, Mac approval, no bodies in the audit file).
- `integrations/chatgpt_mcp/tests/test_chatgpt_gateway_message_e2e.py`: starts a separate Mail process in a temporary directory with fictional agents only, sends through the gateway's HTTP MCP endpoint and checks that the inbox receives exactly one message. It also checks that nothing is sent to an unlisted recipient, after the recipient retires following the preview, while paused, or with Mail stopped. It never touches the live Mail, dashboard, launchd or tunnel.

Sending from the real ChatGPT through the tunnel has not been verified; it needs the user's own setup (Platform permissions, developer mode).
