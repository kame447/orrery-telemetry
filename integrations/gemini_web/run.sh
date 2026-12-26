#!/bin/bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$#" == 0 ]]; then set -- serve; fi
exec python3 "$SCRIPT_DIR/manage.py" "$@"
