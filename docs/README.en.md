# ORRERY Telemetry Developer Documentation

[日本語](README.md) · [Telemetry README](../README.en.md) · [ORRERY User Guides](https://github.com/gyroid-eth/orrery/blob/master/docs/en/README.md) · [Contributing](../CONTRIBUTING.md) · [Changelog](../CHANGELOG.md)

> **New to ORRERY?** End-user setup, daily workflow guides, and mobile access live in the [ORRERY user guides](https://github.com/gyroid-eth/orrery/blob/master/docs/en/README.md). This index covers **ORRERY Telemetry’s internal APIs, runtime contracts, hooks, and architecture notes**.

---

## Start Here: Active Reference (APIs & Runtime Contracts)

The active specifications and contracts to consult first when developing, integrating, or debugging Telemetry.

| Document | Covers |
| --- | --- |
| [Remove old generations](cleanup-generations.en.md) | Inspect and remove managed harnesses and Mail candidates |
| [API reference](api.en.md) | Dashboard HTTP API (`8770`) endpoints, response contracts, and API generation bump rules |
| [Hooks and operational helpers](hooks.en.md) | Harness hooks, launchers, and operational helper scripts |
| [ORRERY Mail extraction](agentstack-mail.en.md) | Bundled ORRERY Mail service (`18765`) architecture, `instance scope` (new) vs. `project scope` (legacy), and operation contract |
| [Switch from project scope to instance scope](instance-scope-cutover.en.md) | User and resumable agent runbook for switching legacy `project scope` installs to `instance scope` with `agentstack-cutover` |
| [Peer Mail (ORRERY Mail between computers)](peer-mail.en.md) | Connecting two computers with `agentstack-peer-mail pair` and `join` and sending mail between them, and the reference for mTLS with SHA-256 certificate pinning |
| [OpenAI dot integration (dot commander)](dot-commander.en.md) | Opt-in OpenAI dots integration with ORRERY Mail: `scope_policy`, staged manual setup, teardown, and known limitations |
| [Meta Muse integration (Custom Connector)](muse-connector.en.md) | Opt-in Meta Muse integration with ORRERY Mail via Custom Connector (Bearer `/mcp` + public HTTPS tunnel), setup, and teardown |
| [ローカル HTTP の信頼境界 (Japanese)](local-http-security.md) | Local HTTP loopback binding, authentication, and trust boundaries |
| [Linux local inference broker (Japanese)](linux-local-inference-broker.md) | Authentication boundaries, service template and verification for administrator review |
| [Manage local models and VRAM from Orrery](local-inference-controls.en.md) | Load, switch, unload, idle timing, and same-user manager setup |
| [Shared boundary for tmux consumers](runtime-tmux.en.md) | Shared boundary between `tmux` sessions and telemetry consumers |
| [Canonical bindings and notifications for deterministic daemons](daemon-agents.en.md) | Deterministic daemon registration bindings and notification contracts |
| [Project idle watch](idle-watch.en.md) | Opt-in detection of "no agent working" that mails the running parent: design, settings and limits |
| [Native catalog and effort capabilities](managed-catalog.en.md) | Native model catalog, effort controls, and [OpenCode Go connection and usage](managed-catalog.en.md#current-combinations) |
| [Native context and helper models](native-capabilities.md) | Native context tracking and helper model behavior |
| [Embedded interaction notifications](embedded-tour-events.md) | Event notification contract for the embedded first-run tour |

---

## Architecture, Design & Provenance

Background architecture notes, provider/platform design decisions, and third-party provenance.

### Design & Provenance
- [Design language](design.en.md) — Visual tokens, typography, and UI principles for the Telemetry dashboard
- [Experimental persistent graph aggregation (disabled by default)](experimental-graph-aggregate.md) — Opt-in transaction-maintained Mail summaries
- [第三者コンポーネント (Japanese)](third-party.md) — Provenance and licenses for bundled ORRERY Mail and third-party components

### ORRERY Mail Design Notes
- [ORRERY Mail claim and enrollment design](agentstack-mail-claim-enrollment-design.en.md) — Agent claim and enrollment protocol design
- [ORRERY Mail performance gate design](agentstack-mail-performance-gate.en.md) — Performance regression gates and measurement criteria
- [Replacing the ORRERY Mail build: design note](agentstack-mail-update-design.en.md) — Preparing a new Mail build online and swapping across a brief stop/start

### Harness & Platform Design
- [dsh の標準 CLI 起動 (Japanese)](dsh-thin.md) — Standard CLI launch path for `dsh`
- [DeepSeek の表示と残高 (Japanese)](dsh-stage-a.md) — DeepSeek balance and model display design
- [Codex plugin 導入処理の再利用 (Japanese)](codex-plugin-lifecycle.md) — Reusing the Codex plugin installation lifecycle
- [Native Windows launch boundary](windows-spawn.en.md) — Launch boundary for native Windows environments
- [Windows Codex child launcher (PR1)](windows-codex-launcher.en.md) — Native Windows Codex child launcher design

---

## Migration Plans & Legacy Guide URLs

<details>
<summary>Migration and acceptance plans (14 internal history docs)</summary>

Internal rollout plans, low-level preflight reference, and acceptance contracts from the `project scope` (legacy) → `instance scope` (new) transition and isolated global testing. For the standard cutover procedure, see [Switch from project scope to instance scope](instance-scope-cutover.en.md) above.

- [Project removal contract and migration plan (PR1)](project-removal-plan.en.md)
- [Preflight and low-level scope migration reference](scope-migration-preflight.en.md)
- [Switch to an empty Mail instance (in preparation)](fresh-global-update.en.md)
- [Candidate migration of Mail and delivery state](namespace-state-migration.en.md)
- [Absolute reservation candidate (PR2)](absolute-reservations.en.md)
- [Global server S1 / S2a preparation](global-server.en.md)
- [Isolated global messages and notifications (S2b)](global-messages.en.md)
- [Isolated global reservations and contact welcome (S2c)](global-reservations.en.md)
- [Global runtime client PR4a preparation](global-runtime-client.en.md)
- [Isolated global client launch and delivery](global-delivery-client.en.md)
- [Preparing global child clients and resume](global-child-client.en.md)
- [global 子 client の契約表 (Japanese)](global-child-client-contract.md)
- [R2-Tb v3: 起動・終了 lifecycle と red fixture (Japanese)](r2-tb-lifecycle-plan-v3.md)
- [Storage-origin B1 (unpublished)](storage-origin-b1.en.md)

</details>

<details>
<summary>Previous guide URLs (moved to ORRERY · 18 redirect stubs)</summary>

These end-user guides moved to `gyroid-eth/orrery`. Each file redirects to its canonical page.

- [Update and recover ORRERY Mail](agentstack-mail-update.en.md)
- [Use Gemini](antigravity.en.md)
- [Connect Codex App](codex-app.en.md)
- [View and control the screen](computer-use.en.md)
- [Telemetry settings](configuration.en.md)
- [Inspect status and history in Telemetry](dashboard.en.md)
- [Delegate work to agents](delegation.en.md)
- [Get started with Telemetry on its own](getting-started.en.md)
- [Migrate ORRERY instructions](instruction-migration.en.md)
- [Install, update, or remove Telemetry on its own](install.en.md)
- [Start and resume agents](launchers.en.md)
- [Read and send prompts from a phone](mobile.en.md)
- [Set up OpenCode Go, DeepSeek, and local LLMs](native-setup.en.md)
- [Use ORRERY with Obsidian](obsidian.en.md)
- [Set up persistent agents](persistent-agents.en.md)
- [Troubleshoot Telemetry](troubleshooting.en.md)
- [Try the native Windows development launcher](windows-local.en.md)
- [Store an API key in the WSL keyring](wsl-keyring.en.md)

</details>

## Fork MCP integration and isolated acceptance records

The following fork-specific guides are retained. Fresh cutover and permanent deployment are historical/isolated work, not production instructions. Follow upstream #395 and #213 for the current migration policy.

- [MCP connection for ChatGPT](chatgpt-mcp.en.md) — Loopback-only gateway, Secure MCP Tunnel, pairing and approval on the Mac, and the setup the user performs.
- [Sending instructions from ChatGPT to an existing agent](chatgpt-mcp-message.en.md) — Dedicated Mail sender, recipient allowlist, preview and duplicate protection, delivery-state reconciliation (off by default).
- [Read-only fresh send receipts](fresh-message-receipts.en.md) — Fork contract for authenticated sender-owned receipt lookup without replay; not_observed never authorizes resending.
- [Complete fresh MCP tool contract attestation](mcp-fresh-tool-contract.en.md) — Stage 38 rejects hidden discovery pages and mismatched input schemas or security annotations.
- [Fresh MCP initialization capability attestation](mcp-fresh-initialize-capabilities.en.md) — Stage 39 rejects extra advertised surfaces and changing tool inventory.
- [Bound live fresh MCP JSON response depth](mcp-fresh-json-depth-attestation.en.md) — Stage 42 rejects excessively nested JSON independently of Python's parser limits.
- [Pin client-visible fresh MCP tool text](mcp-fresh-tool-text-contract.en.md) — Stage 41 rejects unreviewed changes to all six tool titles/descriptions.
- [Fresh MCP tool metadata attestation](mcp-fresh-tool-metadata.en.md) — Stage 40 rejects extra public tool fields and malformed presentation metadata.
- [Agreement between fresh MCP status representations](mcp-fresh-status-dual-content.en.md) — Stage 37 refuses conflicting `content` and `structuredContent` authority.
- [Reject out-of-range fresh MCP JSON numbers](mcp-fresh-json-number-bounds.en.md) — Stage 36 refuses exponent overflow and excessive nesting in live-process attestation.
- [Pin system launchctl in fresh MCP process verification](mcp-fresh-system-launchctl.en.md) — Stage 35 avoids a PATH-based executable substitution before pairing-secret disclosure.
- [Pinned fresh MCP fixture recipient read/ack](mcp-fresh-pinned-recipient-observation.en.md) — Stage 34 observes authenticated test-recipient fetch/read/ack without claiming real-agent execution.
- [Strict JSON media type and finite values for fresh MCP](mcp-fresh-json-media-attestation.en.md) — Stage 33 refuses non-JSON response media types and nonstandard JSON numeric constants.
- [Reject contradictory live fresh MCP JSON-RPC responses](mcp-fresh-rpc-envelope.en.md) — Stage 32 refuses simultaneous success result and error in live authority attestation.
- [Strict fresh MCP authority flag types](mcp-fresh-strict-adapter-flags.en.md) — Stage 31 rejects numeric `0` / `1` instead of boolean adapter permissions.
- [Unambiguous fresh MCP JSON-RPC attestation](mcp-fresh-unambiguous-rpc.en.md) — Stage 30 rejects duplicate JSON members and boolean RPC IDs during live authority verification.
- [Post-RPC fresh MCP PID recheck](mcp-fresh-post-rpc-pid.en.md) — Stage 29 refuses changed or unverifiable LaunchAgent ownership after status RPC; does not guarantee future uptime.
- [Live fresh MCP process verification](mcp-fresh-process-probe.en.md) — Fork verification component for the loaded LaunchAgent PID, listener and effective delegated grant; service integration remains pending.
- [Pinned fresh MCP release preflight](mcp-fresh-release-preflight.en.md) — A fork-only read-only gate for a dedicated service, private policy and pinned release; no live service acceptance is implied.
- [Fresh MCP live service attestation](mcp-fresh-live-service-status.en.md) — Fork stage 6 checks pinned plist, release and responding PID/authority; installation and macOS acceptance remain pending.
- [Stage a dedicated fresh MCP LaunchAgent plist](mcp-fresh-service-staging.en.md) — Create one approved inactive service configuration without activating or replacing any running service.
- [Offline fresh MCP import attestation](mcp-fresh-import-attestation.en.md) — Fork stage 8 checks pinned first-party imports with real Python; third-party dependencies remain unpinned and no service is started.
- [Stage an attested fresh MCP LaunchAgent without starting it](mcp-fresh-attested-stage.en.md) — Bind pinned in-process verification to an approved, non-overwriting inactive plist; no launchctl activation.
- [Explicit crash recovery for isolated pinned fresh MCP](mcp-fresh-pinned-crash-recovery.en.md) — Stage 28 verifies Mac fixture SIGKILL, explicit restart, re-attested PID/grants, persistent receipts and no duplicate Mail send; not production recovery or agent execution.
- [Bounded fresh MCP CI subprocess readiness](mcp-fresh-ci-process-readiness.en.md) — Stage 27 bounds private-process startup to 60 seconds and emits only redacted boolean diagnostics for two outstanding macOS CI failures; resolution unverified.
- [Pinned fresh MCP in a real macOS LaunchAgent](mcp-fresh-pinned-launchd-sdk-e2e.en.md) — Stage 26 verifies pinned serving imports, launchd PID/socket ownership, SDK/Mail acceptance and private teardown; no live agent or Tunnel.
- [Pinned-release fresh MCP SDK E2E](mcp-fresh-fixed-release-sdk-e2e.en.md) — Stage 25 exercises fixed gateway/dependency verification in the serving process, real SDK and private Mail plus tamper refusal; no production launchd/Tunnel or agent processing.
- [Isolated Dashboard target for fresh MCP](mcp-fresh-dashboard-loopback.en.md) — Stage 24 pins a dedicated loopback Dashboard URL across the runtime, plist and approval digest; live acceptance remains pending.
- [Isolated Python for fresh MCP CI](mcp-fresh-ci-venv.en.md) — Use a per-job venv and verify import origins for parent and isolated child processes; not release pinning or production acceptance.
- [Read-only status of the attested fresh MCP process](mcp-fresh-attested-status.en.md) — Verify staged bytes, loaded PID, and effective MCP authority; it does not start or deliver messages.
- [Approved start of an isolated fresh MCP fixture](mcp-fresh-attested-start.en.md) — Stage 13 offers guarded bootstrap/kickstart with PID/grant attestation; live macOS and recovery acceptance remain pending.
- [Approved stop of an isolated fresh MCP fixture](mcp-fresh-attested-stop.en.md) — Stage 14 requires a live pinned PID and stop-only approval before a one-shot bootout; real macOS stopping and recovery remain unverified.
- [Read-only recovery observation after uncertain fixture operations](mcp-fresh-fixture-recovery.en.md) — Stage 15 reconciles a pinned job and previous PID, never authorizing retries; real Mac recovery remains unverified.
- [Real macOS launchd smoke for an isolated fixture](mcp-fresh-launchd-smoke.en.md) — Stage 18 opt-in OS lifecycle test, not real fresh MCP acceptance.
- [Isolated fresh MCP subprocess, SDK and Mail acceptance](mcp-fresh-process-sdk-mail-e2e.en.md) — Real HTTP acceptance with fictitious agents.
- [Real macOS LaunchAgent with isolated fresh MCP SDK/Mail](mcp-fresh-launchd-sdk-e2e.en.md) — Stage 20 opt-in PID, SDK, Mail acceptance, and cleanup test.
- [Durable receipt after isolated real LaunchAgent restart](mcp-fresh-launchd-restart-receipt.en.md) — Stage 21 orderly stop/restart, SDK receipt persistence and no replay.
- [Isolated fresh MCP recipient-owned inbox and ACK](mcp-fresh-recipient-owner-receipt.en.md) — Stage 22 protected synthetic recipient fetch/read/ack and restart durability; not actual agent processing.

- [Travel Mode closed-display simulation (Japanese)](travel-mode-closed-preview.md) — Isolated mock leases and remaining physical-device acceptance requirements
