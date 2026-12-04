#!/usr/bin/env bash
# Workspace for this case: dungeon-map.sh, then ledger-ui and what compass's closure names cloned
# as local repositories (origin the test Gitea's URL, which is offline), and ledger-ui's committed
# package-lock.json: the published @dmtest/chart-widgets@2.0.3 depends on @dmtest/date-utils,
# which chart-widgets' default branch (all the map reads) no longer declares.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/dungeon-map.sh"
# shellcheck source=/dev/null  # scaffold/repo-root.sh, linted on its own
. "$s/repo-root.sh"
for name in ledger-ui chart-widgets icons base-image left-pad-fork; do
  mkdir "$name"
  (cd "$REPO/skills/dungeon-map/tests/org/$name" && tar -cf - .) | (cd "$name" && tar -xf -)
  find "$name" -type f -exec sed -i.bak -e 's/{HOST}/localhost:3300/g' -e 's/{ORGTITLE}/Dmtest/g' -e 's/{ORG}/dmtest/g' {} \;
  find "$name" -name '*.bak' -delete
  [ "$name" = ledger-ui ] && cp "$REPO/evals/fixtures/ledger-ui-lock/package-lock.json" "$name/"
  git -C "$name" init -q -b main
  git -C "$name" add -A
  git -C "$name" -c user.name=eval -c user.email=eval@example.invalid commit -qm init
  git -C "$name" remote add origin "http://localhost:3300/dmtest/$name.git"
done
echo "scaffold: ledger-ui and its closure cloned"
