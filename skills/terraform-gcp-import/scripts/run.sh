#!/usr/bin/env bash
# run.sh -- launcher for tfimport.py (stdlib only): picks a Python 3.10+ and runs it.
# Indexes terraform-provider-google website/docs/{r,d} into ~/.cache/terraform-gcp-import/ (TFIMPORT_DIR).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=""
for cand in "${TFIMPORT_PYTHON:-}" python3 python; do
  [ -n "$cand" ] || continue
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$cand"; break
  fi
done
[ -n "$PY" ] || { echo "terraform-gcp-import: needs Python 3.10+ (set TFIMPORT_PYTHON)" >&2; exit 2; }
exec "$PY" -B "$HERE/tfimport.py" "$@"
