#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "${1:-}" = "verify" ]; then
  shift
  exec python3 "$DIR/verify_eval.py" "$@"
fi
exec python3 "$DIR/optcheck.py" "$@"
