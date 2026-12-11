# Heavy command admission (experimental)

On macOS and Linux, run foreground tests or builds through the optional
`agentstack-resource` command. Worktrees and agents of the same user with the
same HOME share a budget; inference, Mail, MCP and Dashboard are not gated.

```sh
agentstack-resource status
agentstack-resource run -- python -m pytest -q tests/test_example.py
agentstack-resource run --wait-seconds 120 -- make
```

From a checkout, use `./bin/agentstack-resource`. The default is one slot
per four logical CPUs, at least one and at most two. A one-minute load per CPU
of 0.8 or more, a five-minute load per CPU of 1.0 or more, or memory warning
restricts admission to one slot. A one-minute load per CPU of 1.5 or more,
critical memory, or missing observations disables admission. The five-minute
value dampens recovery but is not a full hysteresis state machine. macOS uses
OS memory pressure; Linux uses the MemAvailable / MemTotal approximation
(warning below 15%, critical below 5%). Per-cgroup limits are not supported.
The default wait is 600 seconds; timeout exits with status 75. FIFO is not
guaranteed.

The private lock files in `~/.agentstack/runtime/resource-governor` must not
be deleted; open descriptors, not the presence of files, represent occupancy.
`--state-dir` creates an independent coordination domain for isolated tests.
Running jobs are never automatically interrupted when the budget shrinks.
Signals to the supervisor are forwarded to its direct child. Background
commands, daemonization and complete descendant tracking are unsupported.
If a child closes its inherited descriptor, supervisor failure may release
the slot prematurely. This is cooperative admission, not OS resource
reservation or an enforcement mechanism for direct shell commands, other
users or different HOME directories.

Mail latency and thermal observations, automatic integration with execution
paths, Cockpit configuration and status, and safe interruption/resume are
follow-up work. The separate Mail outage investigation is not resolved by
this command alone.
