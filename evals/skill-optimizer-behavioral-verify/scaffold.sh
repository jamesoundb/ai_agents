#!/usr/bin/env bash
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" skill-optimizer-verify
exec "$s/prepare.sh"
