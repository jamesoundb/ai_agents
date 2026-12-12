#!/usr/bin/env bash
# run.sh -- launcher for buildverify.py (stdlib only): picks a Python 3.10+ and runs it. Reads the
# dungeon map like compass; runs only resolution commands (go list, npm --ignore-scripts in a
# temporary copy, pip --dry-run --only-binary, helm template, kustomize build) in the clone.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=""
for cand in "${BUILD_VERIFY_PYTHON:-}" python3 python; do
  [ -n "$cand" ] || continue
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$cand"; break
  fi
done
[ -n "$PY" ] || { echo "build-verify: needs Python 3.10+ (set BUILD_VERIFY_PYTHON)" >&2; exit 2; }
exec "$PY" -B "$HERE/buildverify.py" "$@"
