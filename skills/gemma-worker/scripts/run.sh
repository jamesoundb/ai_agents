#!/usr/bin/env bash
# run.sh — portable launcher for gemma_worker.py (stdlib only, no virtualenv needed).
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${PYTHON:-python3}" "$DIR/gemma_worker.py" "$@"
