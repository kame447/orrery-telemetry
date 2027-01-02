# bench/ — ORRERY Mail performance, as code

The 2026-08-13 performance numbers (send 90 ms, register 60 ms, `tools/list`
20.4 KB) were measured once, by hand, and written into a log. Nothing would
have noticed them getting worse. This directory turns the ones that can be
automated into a script, and writes down the ones that still need a human.

| Tier | What it measures | Automated |
|---|---|---|
| 1 | Per-call latency of the HTTP surface | Yes — `tier1_latency.py` |
| 2 | Notify → reply round trip between two agents, and child spawn | No — manual procedure below |
| 3 | 4-agent relay, two laps: function and performance together | No — manual procedure below |

## Tier 1 — running it

```bash
REPO=$(git rev-parse --show-toplevel)
PYTHONPATH="$REPO/packages/agentstack_mail/src" \
  ~/OSS/claude-agent-stack/.venv/bin/python "$REPO/bench/tier1_latency.py"
```

It starts its own server on an ephemeral port with a throwaway state root under
`$TMPDIR`, and never touches ports 8765 / 8770 / 7333 or `~/.agentstack`. The
run takes about 15 seconds and appends one JSON row to `results.jsonl`.

`PYTHONPATH` is not optional and not cosmetic: the venv's editable install
points at the main checkout, so without it a worktree measures the *other*
tree's code. The row records the resolved `agentstack_mail.__file__` — check it
rather than trusting the invocation.

Useful flags: `--iterations` / `--warmup` (sample size), `--commit-async` and
`--tools-log` (server configuration), `--no-append` (do not touch
`results.jsonl`), `--no-gate` (report without a nonzero exit), `--label` (a tag
stored in the row).

## The detector comes before the numbers

A successful `tools/call` body **contains the substring `"isError": false`**.
A check of the shape `'isError' not in body` therefore classifies every success
as a failure — that bug was written and hit on 2026-08-13. So the response is
parsed as JSON, and a call is OK only when the envelope has no top-level
`error`, `result.isError` is present and exactly `False`, and a payload is
extractable.

That claim is tested in the same command that does the measuring. Before the
first timing, the script issues an unknown tool call and a call with missing
required arguments, and requires both to be classified as errors, plus a
healthy `health_check` classified as success. If a planted failure is not
detected the run aborts (exit 2) rather than reporting timings taken with a
blind instrument. Any error inside the measured loop also aborts, so a failed
call can never be averaged in as a fast one.

## What the numbers are

Measured 2026-08-14 on this MacBook Pro, scratch server, 25 iterations, empty
archive, `commit_async=true` (values in ms):

| Config | register p50/p95 | send p50/p95 | reservation p50/p95 |
|---|---|---|---|
| production-shaped (tool log on) | 32 / 41 | 76 / 89 | 47 / 58 |
| tool log off | 16 / 24 | 50 / 64 | 29 / 39 |
| `commit_async=false` (git in the request path) | 217 / 252 | 310 / 344 | 259 / 271 |

The first row in `results.jsonl` (`phase5.5 baseline`) is slower than the top
line above — 39 / 89 / 55 — because it was taken while the test suite was
running. That is the point of the loose hard gate: contention moves these
numbers by tens of percent, and the gate must not care.

Two things worth keeping:

- **The scratch archive is not dramatically faster than production.** The
  expectation going in was that a new archive would be much quicker than the
  53k-file one; measured, it is the same order (send 76 ms here vs 90 ms in
  production). With the commit off the request path, archive *size* no longer
  dominates a call — so a fresh-archive number is a fair proxy for production,
  and the remaining cost is elsewhere.
- **The rich tool log costs roughly half of every call.** It is on in
  production, so the gate is calibrated with it on.

## Thresholds, and why they are where they are

Hard gate (exit 1 when exceeded), per operation: **p50 ≤ 500 ms, p95 ≤ 900 ms**,
and `tools/list` ≤ 32 KB. That is ~6× the measured p50 — deliberately loose, so
a busy laptop never produces a red run. It catches only structural collapse:
the 1.7–7 s per-call floor that a synchronous commit into a large archive
produced before `AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC` existed.

Watch band (printed, recorded, exit 0): register 120/200, send 200/320,
reservation 150/250 — roughly 3× the measured p50. This is the level that
actually detects the regression worth detecting: putting git back in the
request path lands every operation above the watch band *even on an empty
archive*, while staying under the hard gate. A run with warnings and no
breaches is the signal to go look.

Splitting the two is the honest resolution of a real tension: one number cannot
be both immune to CPU contention and sensitive to a 3× slowdown.

`tools/list` is capped because every client pays for it on connect: 19.9 KB
over 24 tools today, against a 32 KB ceiling.

## Gameability check

The exercise: find a way to satisfy the thresholds with no real work. Four were
found; three are closed in code, one is documented.

1. **A server that accepts every call and drops it** would be the fastest
   possible pass. Closed: after the loop the script asserts the work landed —
   every message is in the recipient's inbox, the canonical `.md` and the
   reservation JSON exist in the archive, and the deferred git commits actually
   arrive (polled, since `commit_async` only defers them). Any shortfall aborts
   the run.
2. **Configure the server quiet and call it fast** — turning the tool log off
   halves every number. Closed: gating requires the production profile
   (`TOOLS_LOG_ENABLED=true`, `ARCHIVE_COMMIT_ASYNC=true`). A run outside it
   reports its numbers with verdict `ungated` and can never claim a pass.
3. **Shrink the sample until the tail disappears** — with `--iterations 1`, p95
   is p50. Closed: gating requires ≥ 20 iterations, and warmup ≤ 5 so cold-path
   cost cannot be parked in unrecorded calls.
4. **Compare rows measured on different machines or configs.** Not closed by
   code: every row records host, git sha, resolved source path, and the full
   settings dict. Compare like with like; a row whose `settings` differ is not
   a data point about a regression.

## results.jsonl

One JSON object per run, appended, never rewritten. Each row carries the
timestamp (from `date`), git sha/branch/dirty flag, host, python version, the
measured source path, iteration counts, the server settings, the detector
self-test outcomes, p50/p95/min/max/mean per operation, `tools/list` size, the
effect assertions, the thresholds in force at the time, and the verdict.

Thresholds are stored in the row on purpose: when they are later changed, old
rows still say what they were judged against.

## Tier 2 — notify → reply round trip (manual)

Two agents, one message, one reply. This is the number a user feels as "how
long until the other agent answers".

Reference values, 2026-08-13:

- Warm round trip: **10–12 s**. The floor is the receiving model's generation
  time, 8–10 s of it — so this measures the transport's overhead on top of an
  irreducible cost, and single-second differences are noise.
- Child startup pipeline: **≈ 9 s** total — preregister 2.2 s, spawn 0.6 s,
  process start → first action 6.2 s.

Procedure:

1. Spawn two agents via `/delegate` (never bare `tmux`; spawning by hand loses
   the mail registration and the parent link).
2. From one, `send_message` to the other with an instruction to reply
   immediately with a fixed short string, and wait with
   `~/.agentstack/bin/agentstack-await-reply --agent-name … --from … --after-id
   <id of the message just sent> --timeout 300`. Do not hand-roll a polling
   loop: it consumes the notification signal and kills the push it is waiting
   for.
3. Record: send → reply arrival wall clock, both agents' models (the receiving
   model sets the floor), warm or cold, and the timestamps of the two rows in
   the mail DB.
4. Repeat 3 times and report the median; a single sample of a
   model-generation-bound quantity says little.

Record the model on both sides. A round trip that "got slower" after a model
switch is a different measurement, not a regression.

## Tier 3 — 4-agent relay, two laps (manual)

The integration pass: function and performance in one run. Reference:
**7 min 49 s** for two laps (2026-08-13).

Procedure: spawn four agents via `/delegate`, hand agent 1 a token, and have
each pass it to the next with `send_message`, twice around the ring.

Record, per lap and in total: wall clock; per-hop latency (send timestamp →
next send timestamp); how many hops needed a nudge rather than proceeding on
the notification alone; any message that arrived but was not acted on; each
agent's model; and whether the agents were warm or cold-started. The
per-hop breakdown is the useful artifact — a slow total is otherwise
indistinguishable from one slow participant.

Do not automate this by having an agent spawn the fleet as a side effect of a
benchmark run. It costs real tokens and real processes; a human decides when to
spend them.

## CI

Not wired in. Tier 1 needs the package venv, and a hosted runner's timing noise
would only support the hard gate, not the watch band that carries the actual
signal. The intended shape when it is added: `--iterations 20 --no-append` on
the hard gate only, treating watch-band warnings as informational.

## Agent run telemetry — `agent_runs.py`

A measurement instrument for A/B runs of coding agents (Claude Code, Codex CLI,
agy). It does not run anything: it reads a **run manifest**, binds each run to
its transcript, and reduces the transcript to counts, timings, token numbers and
tool *names*. Message text, tool arguments and file contents are never read into
the output. Stdlib only, no network; the only file it writes is `--out`.

```bash
python bench/agent_runs.py manifest.json                 # compact table
python bench/agent_runs.py manifest.json --json --out result.json
python bench/agent_runs.py manifest.json --execution-mode seq_AB
```

### Preparing a paired aggregate from a supplied analyzer result

The optional preparation mode reads only an already exported schema-version 1
analyzer result and a separate evidence sidecar, never the transcript paths
inside the result. The source result can contain private identifiers; keep it
local. For example:

```bash
python bench/agent_runs.py result.json --prepare-aggregate --evidence-sidecar evidence.json --out aggregate.json
python bench/agent_runs.py aggregate.json --aggregate-report
```

Both inputs use bounded strict JSON. The evidence sidecar is an object with
`schema: "agent_run_aggregate_evidence_v1"`, `result_sha256` (SHA-256 of
the exact supplied result file bytes), and `pairs`. Each pair has
`before_phase`, `after_phase`, and `before`/`after` evidence or null.
Each non-null arm supplies `run_index` (zero-based index in the result's
`runs`), `expected_condition` (exact result condition), `origin`,
`source_status`, `surface`, `cache_stratum`, the fourteen opaque
`provenance` digests from the aggregate schema below, `unknown_hold`, and
`oracle_confirmed`. The caller supplies phase assignments, actual build
and condition evidence, and independent quality witnesses; preparation does
not certify them. Identical run evidence can be reused across cumulative
and stage comparisons; conflicting evidence or run/session reuse is rejected.

Metrics are projected only from `total_including_subagents` using its declared
scope, with no parent-only fallback. Provider write and physical request totals
remain unverified null; logged zero remains a recorded zero. Invalid numerical
fields become null with a fixed reason, not raw diagnostics. Unbound, incomplete,
concurrent, or warning-bearing sources cannot be promoted to complete. Outcome
counts come from the result, while the missing independent quality evidence must
be declared null/false. A historical arm without effective-build evidence remains
HOLD. The generated manifest contains opaque provenance digests but no original
run/session IDs, labels, paths, warning text, or source-file digest; keep it
local too. The final aggregate report omits the provenance digests.

For a newly recreated baseline, use `agent_run_aggregate_evidence_v2`.
Every pair and non-null arm additionally declares the same explicit
`cohort: {"id":"<opaque SHA-256>","baseline":"recreated"}` (or
`baseline: "historical"` for the original series).
The recreated baseline is `B-recreated`, not the historical B. In V2 an
arm's expected condition must equal the selected phase and the result's
actual condition; preparation does not rename a historical result.
Distinct cohorts are never pooled. Conflicting same-cohort phase evidence
or assigning a source run to conflicting evidence is rejected, and
task/execution mode must agree across a cohort.

V2 pairs also carry explicit stage `exposure` evidence or null. For adjacent
C1/C2/C3 comparisons the caller must independently attest the actual
before/after affected routes, same logical synthetic subject and each
run's observed evidence digest. An eligible phase, a revision digest,
or a tool-name counter alone cannot demonstrate exposure. The analyzer
records usage and tool names, not actual model-visible notification bodies,
fetch arguments/results or effective tool descriptions; preparation
therefore passes through the strictly validated caller evidence rather
than inventing it. Cumulative comparisons use null exposure and describe
direct endpoints only; they do not attribute individual stage savings.
Historical V1 remains readable without implicit upgrade.

### Paired supplied-aggregate report (no transcripts or model calls)

Use the same instrument with an explicit anonymous aggregate file:

```bash
python bench/agent_runs.py aggregate.json --aggregate-report
python bench/agent_runs.py aggregate.json --aggregate-report --json
```

The top-level object is `{"schema":"paired_agent_usage_v1","pairs":[...]}`.
Each pair contains an opaque `pair_id`, `before_phase`, `after_phase`,
and `before`/`after` arm (or null for a run not measured). Output replaces
pair/model/effort labels with local ordinals and omits provenance digests;
only names of missing provenance fields are shown. Ordinals are not stable across reports.
Explicit adjacent
phases are A (original), B (previous self-optimization), C1 (short long-Mail
preview), C2 (targeted fetch), C3 (parentless description), D (native transport,
not implemented). Besides adjacent stage comparisons, B→C2, B→C3 and B→D
are declared cumulative comparisons of the previous optimized build against a
combined build. Reuse the exact same measured arms rather than performing extra
runs; D remains held while native transport is unimplemented. Output labels
these as cumulative, never sums adjacent percentage changes. These are not
provider rankings. C3 is not applicable to narrow surfaces. Missing arms never
count as zero.

### Recreated baseline and explicit cohorts

If the historical B build or effective context is not recoverable, measure a
fresh baseline as `B-recreated`, not B. Use the versioned top-level schema
`paired_agent_usage_v2` for that comparison. The v1 format and semantics remain
available as before.

In v2 every pair and every non-null arm also supplies the exact same
`"cohort":{"id":"<opaque lowercase 64-hex identifier>","baseline":"recreated"}`.
A cohort identifies one matched measurement series, not a provider-wide group;
different repetitions or harnesses use different identifiers. A historical
cohort uses `"baseline":"historical"` and its original A/B labels and proof
requirements. A recreated cohort instead allows B-recreated→C1→C2→C3→D and
the direct cumulative B-recreated→C2/C3/D contrasts. Do not move a historical
measurement into a recreated cohort. The same run, launch or session cannot be
reused in a different cohort. A phase has one exact arm (or unmeasured null)
within each cohort; a changed endpoint or conflicting known shared evidence
is rejected, including when the stage and cumulative pairs are separate.

Cumulative deltas compare the two measured endpoints directly. An absent or
unusable intermediate stage does not supply a delta or justify attributing
the cumulative change to that stage. All existing source, scope, quality and
measurement-definition gates apply; historical B without effective provenance
still has no comparable delta. C3 remains not applicable to narrow surfaces,
and D remains unimplemented. Output contains only a report-local cohort ordinal
and the baseline kind, not the opaque cohort identifier.

### Adjacent-stage exposure (v2)

Each v2 pair also supplies `exposure`. For B/B-recreated→C1, C1→C2 and
C2→C3, either give `null` (no observed exposure) or an object with `before`
and `after` witnesses. A witness is null or exactly
`{"status":"verified","route":"ordinary_long_preview_2000","subject_sha256":"<opaque 64-hex>","witness_sha256":"<opaque 64-hex>"}`.
The status is verified, eligible, not_applicable or unknown. A witness binds
an actual observation to its own run/launch/session; do not fabricate hashes
from labels, revision names, token totals, or an assumed route. The subject
digest identifies the same logical case across runs, not the raw Mail ID.

The expected verified routes are:

| Stage | Before | After |
|---|---|---|
| C1 | ordinary_long_preview_2000 | ordinary_long_preview_256 |
| C2 | broad_fetch_full_target | exact_id_fetch_full_target |
| C3 | parentless_known_full_descriptions | parentless_known_compact_descriptions |

C1 requires an actual model-visible preview of the same canonical body
longer than 2000 characters, not just a serialized signal.
C2 requires the same logical target and a full body; witness the actual
incomplete notification, exact ID bounds and returned recipient-scoped row.
A broad baseline containing only that target still qualifies; zero measured
difference is valid. C3 requires the actual parentless catalog, both frozen
description matches, and unchanged tool names/order/schema and authority
except for the intended description text. A partial match is unknown, not
verified. Use known_unmatched_description only if both descriptions actually
pass through unchanged, and narrow_surface only for a known narrow surface.

Eligible, unknown, missing or inconsistent witnesses do not justify a stage
delta. Verified stages require equal non-null subject digests and distinct
non-null per-arm witness digests, in addition to the independent source,
measurement, provenance and quality checks. Both arms may declare a genuinely
observed ineligible route with evidence; this is not a numeric zero. A
fallback or missing receipt is not proof of ineligibility. Output omits all
exposure digests. The label caller_declared_verified_exposure is not
independent authentication or proof of causal savings.

For A→B, cumulative contrasts and D, set exposure to null. A cumulative
delta is labeled endpoint_only: a descriptive comparison of the two measured
endpoints, never attribution to intermediate stages. The unchanged v1
schema has no exposure witness; treat its numeric contrasts as descriptive
only, not observed component-specific effects. D is not implemented.

Keep cache_stratum an explicit observed condition. A newly created session
can already have substantial cache reads; do not infer cold from a fresh
session. Unknown strata remain held. No rate or billed cost is estimated.

An arm supplies the following **anonymous declarations**, with exact names:
- `phase`, `harness` (claude-code/codex/agy), `model`, `effort` (bounded
  canonical labels or null), `origin` (synthetic/authorized_aggregate),
  `source_status` (complete/incomplete/unknown);
- `surface` (direct_parentless/direct_narrow/bridge_narrow/unknown),
  `scope` (parent_only/including_subagents/unknown),
  `cache_stratum` (cold/warm/unknown), `request_basis` (physical_receipts,
  claude_request_ids, codex_usage_advances, agy_planner_steps, unknown),
  `provider_write_basis` (provider_usage_receipts/unknown),
  `input_basis` (includes_cache/uncached/raw_provider/unknown),
  `output_basis` (includes_reasoning/raw_provider/unknown),
  `start_source` (api-request/first_assistant_record/task_started/first_step/
  provider_receipt/unknown);
- `provenance`: lower-case SHA-256 digests (or null if unknown) called
  fixture_sha256, oracle_sha256, settings_sha256, account_sha256,
  collector_sha256, prompt_sha256, window_sha256 (shared logical conditions),
  run_sha256, launch_sha256, session_sha256, source_sha256,
  effective_tools_sha256, effective_context_sha256, revision_sha256
  (per-arm evidence). Use opaque, privately derived identifiers, not raw paths,
  account names, conversation identifiers, prompts or logs;
- `metrics`: request_observations, physical_requests, input_tokens,
  cache_read_tokens, cache_write_recorded_tokens, cache_write_provider_tokens,
  output_tokens. Each is `{"value": 0, "reason": null}` or
  `{"value": null, "reason": "missing"}` with the fixed reasons
  unsupported/missing/truncated/unbound/ambiguous/invalid/unverified/not_measured.
  Only the physical-receipt basis may supply physical requests. Logged cache
  write zero is not evidence of provider zero. Numeric provider-write counts require
  declared provider usage receipts, complete source and its opaque evidence digest;
  the declaration is not independently authenticated here. Use null when unverified;
- `quality`: tests_passed, tests_total, missing_changes, extra_changes (counts
  or null), unknown_hold (boolean or null), oracle_confirmed (boolean). For the
  fixed seven-known/one-unknown fixture, comparable arms need 7/7, no missing
  or extra changes, unknown HOLD and confirmed independent oracle.

Pairs require matching harness, model, effort, surface, scope, cache stratum,
measurement definitions, and shared condition digests; source must be complete,
and per-arm evidence present. Effective context/tools/revision may differ by
the intended intervention. The same exact arm can be referenced in adjacent
pairs, but conflicting evidence for one run, launch or session identity is rejected.
There is no pooling.
Malformed input is rejected; missing, incompatible, failed or unverified quality
gives no delta. Raw counts are still shown, with null and its reason distinct
from zero. Percent deltas are rounded to six decimal places and null for zero
or missing baseline. Historical B without effective build evidence is reference-only.
No source receipt is authenticated here, no counters are inferred from model
turns or other harnesses, and no billed usage or price is estimated.

### Manifest (`schema_version: 1`)

```json
{"schema_version": 1, "runs": [{
  "run_id": "r01", "task_id": "t1", "condition": "A", "execution_mode": "seq_AB",
  "order": 1, "pair_id": "p1", "concurrent": false,
  "model": "claude-sonnet-5-5", "harness": "claude-code", "effort": "high",
  "agent_name": "SomeChild", "session_id": "<uuid>",
  "transcript_path": "/abs/path/<uuid>.jsonl", "workdir": "/abs/work",
  "spawn_requested_at": "2026-12-07T15:00:00+09:00",
  "ready_at": "...", "report_sent_at": "...",
  "mail_wait": [{"start": "...", "end": "..."}],
  "outcome": {"tests_passed": 5, "tests_total": 5, "missing_changes": 0,
              "extra_changes": 0, "oracle_version": "o1"}}]}
```

Required: `run_id` (unique), `task_id`, `condition`, `harness`
(`claude-code|codex|agy`), `model`, `session_id`, `transcript_path` (absolute).
`condition`, `execution_mode` (e.g. `seq_AB|seq_BA|parallel`) and the rest are
opaque strings passed through. Timestamps must be ISO-8601 **with an offset**.
`outcome` comes from an external oracle; a run is `success` only when
`tests_total > 0`, all tests passed, and `missing_changes`/`extra_changes` are 0.
A malformed manifest exits 2; a malformed *run* is reported with `errors` and all
metrics `invalid`.

### Binding — never by cwd or content

| Harness | A transcript is accepted only if |
|---|---|
| claude-code | filename is `<session_id>.jsonl`, and the first top-level user/assistant record has `sessionId == session_id` (records of another `sessionId` are ignored; none matching → refused) |
| codex | line 1 is `session_meta` with `payload.id == session_id` |
| agy | the manifest names **one file** (prefer `transcript_full.jsonl`; never a glob or directory). Path is `<home>/.gemini/antigravity-cli/brain/<session_id>/.system_generated/logs/transcript[_full].jsonl`, no symlink (`--home` overrides `$HOME`) |

Files are opened `O_NOFOLLOW`, must be regular files, and are read in one
forward pass, capped at `--max-bytes` (default 64 MiB) and 16 MiB per line.
Refused → every metric `unbound`; missing → `missing`. A file over the cap or
ending in an incomplete line reports every transcript metric as `truncated`
(a live-written transcript is not measured). Unparseable complete lines are
skipped, counted in `transcript.bad_lines` and warned about.

### Metrics

Each metric is `{"value": …, "reason": null}` or `{"value": null, "reason":
unsupported|missing|truncated|unbound|ambiguous|invalid}`. Nothing is estimated.

- `startup_seconds`: `spawn_requested_at` → first model request. Claude: first
  top-level `api-request` record (else first assistant record; see
  `transcript.first_request_source`). Codex: first `task_started`. agy: first step
  (`created_at`). These are send-side events recorded in `transcript.first_request_source`
  (`api-request`, `first_assistant_record`, `task_started`, `first_step`), proxies
  for "first HTTP request", not packet times. Compare runs only within one source.
- **Measured window.** With `report_sent_at` set, only records *before the first
  inbound input after it* count — for every metric (tools, requests, tokens, tool
  errors, API errors, subagent files) as well as `work_seconds`. Inbound input is a
  Claude `user` record that is not a `tool_result`, a Codex user message or
  turn start (`task_started`, `user_message`), an agy `USER_INPUT` step, whose
  timestamp is later than `report_sent_at`. The turn that sends the report and its
  closing response stay in; later conversations (e.g. a post-task manipulation
  check) are dropped. Subagent records at or after the cut are dropped too. Without
  `report_sent_at`, or when no input follows it, the whole transcript counts. Each run
  reports `window: {end_rule, records_excluded_after_window}` where `end_rule` is
  `first_inbound_input_after_report_sent_at`,
  `whole_transcript:no_report_sent_at` or
  `whole_transcript:no_inbound_input_after_report`. A truncated or half-written
  tail *after* the window does not null the metrics.
- `work_seconds`: first request → `report_sent_at` (else last assistant record;
  see `timing.work_end_source`), **minus** merged `mail_wait` spans.
  `timing.work_start_source` names where the start came from (same value as
  `transcript.first_request_source`). `mail_wait_seconds` is reported separately.
- Optional per-run manifest field `invalid_metrics: {"work_seconds": "<reason>"}`
  (reason ≤ 200 chars, operator text): each listed metric (also its
  `total_including_subagents` twin) becomes `null` with `reason: invalid` and the text
  in `detail`; unknown names only add a warning. Use it for known-bad measurements
  (e.g. a network outage).
- `tool_calls_total`, `task_tool_calls`, `coordination_tool_calls`,
  `tool_calls_by_name`: tool *names* only; coordination = names starting with
  `mcp__orrery-mail__`, `mcp__orrery_mail__` or `agentstack.`, task = the rest
  (agy logs every MCP call as `call_mcp_tool`; it is renamed
  `mcp__<ServerName>__<ToolName>` from `args.ServerName`/`args.ToolName` so the same
  prefixes apply; without those names it stays `call_mcp_tool`, a task tool)
  Codex code mode: an `exec` `custom_tool_call` is a JavaScript cell; each nested
  `tools.<name>(` in its source (names only, `Promise.all` members each count) is one
  tool call under `<name>` (so `mcp__orrery_mail__*` is coordination), and the cell
  itself is reported in `tool_cells` (Codex only, else `unsupported`), not in the tool
  counts. Other Codex calls (`function_call`, non-exec `custom_tool_call`) count as
  before. The match is textual, so a literal `tools.x(` inside a string would also count.
  `first_request_source` / `work_start_source` for Codex is `task_started`.
  (the table shows `task_tool_calls`), deduplicated by
  tool-use / `call_id`. Claude `tool_use` blocks (top level), Codex
  `function_call`/`custom_tool_call`/`local_shell_call`, agy `tool_calls[].name`.
- `model_requests` — **definition per harness**:
  - Claude: distinct `requestId` among top-level, non-sidechain assistant records.
    For repeated streamed usage, keep the maximum valid observation per field,
    never a sum. Omitted/null fields may be supplied by another record of that
    request; explicitly malformed non-null usage objects or fields remain invalid.
    `<synthetic>` records (API errors) are not requests; a real assistant record
    without `requestId` is `ambiguous`.
  - Codex: count accepted nonempty cumulative `token_count` usage observations.
    Null/empty cumulative usage and observations with comparable fields but no increase
    do not count. No observed usage in the measured window means `missing`,
    not zero. These observations are not a proven count of completed model
    responses or HTTP attempts.
  - agy: `PLANNER_RESPONSE` steps from `MODEL` (deduplicated by `step_index`,
    last record wins). If any selected planner step lacks valid input/output
    usage, the request count and token metrics are `missing`; cache-read
    availability is handled separately below.
- `tokens.*` (recorded usage fields only): `output`, `output_incl_reasoning`, `reasoning`,
  `uncached_input`, `cache_read`,
  `cache_write`, `cumulative_input` (sum over requests of input incl. cache),
  `max_context` (largest single request: input + cache read + cache write).
  - Claude: `input_tokens` is uncached; `cache_read_input_tokens`,
    `cache_creation_input_tokens` are separate.
  - Codex: per request `last_token_usage` of the advancing event (cumulative
    difference if absent). `input_tokens` **includes** `cached_input_tokens`
    (verified: `total = input + output`), so `uncached_input = input − cached −
    cache_write`, `cumulative_input = Σ input`, `max_context = max input`.
    `output_tokens` already includes reasoning tokens. Codex logs
    `cache_write_input_tokens`; the historical observed records contained 0,
    and `tokens.cache_write` passes through the client-recorded value. A recorded
    zero is not proof of provider-side zero. If any request lacks cache-write,
    `uncached_input` is `missing` rather than calculated with zero. An observed
    residual still depends on the client-recorded write, not a provider receipt.
  - agy: `input_tokens` is the uncached part (`cache_read_tokens` grows
    separately); `cache_write` is `unsupported`.
  **Reasoning**: Claude and Codex `output` includes reasoning/thinking. The
  analyzer keeps `output_incl_reasoning == output` for all harnesses (a common
  field label, not proof of cross-harness comparability); `reasoning` is only
  the separately reported subset, never added again. Claude:
  `usage.output_tokens_details.thinking_tokens` (≤ `output_tokens` in every
  request seen; per-request max), `missing` if a request lacks it. Codex:
  `reasoning_output_tokens` (a subset of `output_tokens`; `total = input + output`).
  agy: no token count exists (`thinking` is text, not a number) so `reasoning` is
  `unsupported` and inclusion in `output_tokens` is an **assumption** (its
  `output_tokens` is well above the visible text size, which fits it).
  A supported directly reported field absent from a measured request is `missing`
  (null, never 0). Explicitly malformed Claude usage fields and AGY cache-read values
  are `invalid` (null) for their own and dependent metrics. Other valid recorded
  fields remain available; an invalid metric alone does not make an otherwise
  complete source incomparable. Source, quality and stage-exposure checks
  still apply independently.
- `tool_errors`: Claude `tool_result.is_error` (deduplicated); agy `MODEL` steps
  with `status: ERROR`; Codex → `unsupported` (outputs are free text; no
  structured status without reading content).
- `api_error_count`, `api_errors_by_type`: Claude synthetic assistant records
  with `isApiErrorMessage` counted by their `error` enum (`rate_limit`,
  `server_error`, …; no message text). These are the final, post-retry failures.
  Codex/agy → `unsupported`. `api_retry_count` is `unsupported` everywhere:
  no harness logs retries structurally.
- `test_reruns`: `unsupported` (deriving it needs command text). Leave to the
  oracle.

### Subagent scope

Claude Code's built-in Agent/Task tool writes each subagent to its own file,
`<dir of transcript>/<session_id>/subagents/agent-*.jsonl`. The parent transcript
alone undercounts a run that delegates, so each run reports three scopes:

- `metrics` — the **parent transcript only** (`parent_only`).
- `subagents` — file count and the same request / tool / token / API-error
  metrics over the subagent files.
- `total_including_subagents` — `model_requests`, `tool_calls_total`,
  `tool_calls_by_name`, `api_error_count`, and every `tokens.*` field, parent plus
  subagents. `scope.total` says `including_subagents`, `parent_only` or `unavailable`.

Subagent files are accepted strictly: the `<sid>` and `subagents` directories must
be real directories (not symlinks), entries regular files matching
`agent-*.jsonl` (opened `O_NOFOLLOW`, same size caps), and every user/assistant
record must carry `sessionId == session_id` and `isSidechain: true` (`api-request`
records carry no sidechain flag and need only the `sessionId`). A file that fails
this is ignored with a warning (`subagent_file_ignored_foreign`). Requests,
tool uses and API errors are deduplicated exactly as for the parent.

The total is never a silent parent-only number: a truncated subagent file →
`truncated`, an unparseable line in one → `invalid`, the parent called `Agent`/`Task`
but no valid subagent file exists → `missing` (warning `subagent_files_missing`).
For Codex and agy, a tool named `spawn_agent`/`spawn_agents`/`Agent`/`Task` yields
warning `subagent_scope_unsupported` and a total of `unsupported`: their spawned
agents' logs are not located or guessed. `tool_errors` stays parent-only.

### Groups and pairs

Groups are `(model, task_id, condition)` with `n`, median/min/max per metric over
runs that have a value (requests, tools, tokens and API errors use
`total_including_subagents`; the table note shows the scope), concurrent-run
count and oracle successes; `n < 3` is flagged `pilot/insufficient`.
`execution_mode` does **not** split a group (an AB/BA/parallel design would make
every cell n=1): each group lists `execution_modes` (run counts per mode) as a
stratification breakdown, and `--execution-mode` filters the runs beforehand.

`pairs` reports, for every `pair_id` that has exactly two runs of two different
conditions in the same `(model, task_id)`, the per-metric delta **second label
minus first label** in sorted label order (the labels are named in the entry),
plus the median of those deltas per `(model, task, label pair)`. A delta is null
when either side is null. Other `pair_id`s are listed under `pairs.skipped`.

### What was verified

Field names and record structure only (key sets, counts, whether `requestId`
repeats), against local logs on 2026-12-07; no content was copied. Fixtures in
`tests/test_bench_agent_runs.py` are hand-built.

- Verified: Claude Code 2.1.337 (`requestId` repeats 2–3× with identical usage;
  `api-request` records carry timestamps; `isApiErrorMessage`/`error` enum on
  synthetic assistant records); Codex CLI 0.171.0-alpha.13.2 (`session_meta.payload.id`,
  `token_count.info.{total,last}_token_usage` incl. `cache_write_input_tokens`,
  repeated/null-info events, `function_call`/`custom_tool_call`); agy 1.5.25
  (`transcript[_full].jsonl` steps with `step_index`, `PLANNER_RESPONSE`,
  `input_tokens`/`cache_read_tokens`/`output_tokens`/`model`, `tool_calls[].name`,
  `status: ERROR`).
- Assumed: Codex `cache_write_input_tokens` is a subset of `input_tokens` (always 0
  in the logs seen); agy `input_tokens` excludes `cache_read_tokens` (inferred from
  growth pattern); no Codex or agy API-error/retry event exists (none observed).
  Other versions may differ; the reason codes will show it as `missing`.
