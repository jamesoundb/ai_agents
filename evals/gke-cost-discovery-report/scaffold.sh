#!/usr/bin/env bash
# Workspace for this case: the k8s-discovery fixture (raw collect.sh inputs only), then prepare.sh.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-discovery
exec "$s/prepare.sh"
