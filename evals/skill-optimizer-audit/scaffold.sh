#!/usr/bin/env bash
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" skill-optimizer-bloat
exec "$s/prepare.sh"
