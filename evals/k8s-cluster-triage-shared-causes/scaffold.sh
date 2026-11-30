#!/usr/bin/env bash
# Workspace for this case: cluster-snapshot.sh only (a broad sweep needs no manifests).
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
exec "$s/cluster-snapshot.sh"
