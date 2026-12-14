#!/bin/bash
# Installed entry point. Reuse the selected legacy runtime and Python.
set -euo pipefail
fail() { printf 'agentstack-declared-wait: %s\n' "$*" >&2; exit 1; }
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_HOME="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$STACK_HOME/env.sh"
[[ -r "$ENV_FILE" ]] || fail "installed environment unavailable"
[[ -z "${AGENTSTACK_FRESH_CLIENT_CONTEXT:-}" ]] || fail "fresh mode is unsupported by this entry"
unset AGENTSTACK_PYTHON
[[ -r "$SCRIPT_DIR/lib/global-client-loader.sh" ]] || fail "runtime loader unavailable"
source "$SCRIPT_DIR/lib/global-client-loader.sh"
ags_client_bootstrap "$ENV_FILE" --system || fail "installed runtime unavailable"
[[ "${AGENTSTACK_RUNTIME_MODE:-}" == legacy ]] || fail "legacy runtime required"
PYTHON_BIN="${AGENTSTACK_PYTHON:-}"
[[ "$PYTHON_BIN" == /* && -x "$PYTHON_BIN" ]] || fail "installed Python unavailable"
[[ -r "$SCRIPT_DIR/agentstack-declared-wait.py" ]] || fail "implementation unavailable"
exec "$PYTHON_BIN" "$SCRIPT_DIR/agentstack-declared-wait.py" "$@"
