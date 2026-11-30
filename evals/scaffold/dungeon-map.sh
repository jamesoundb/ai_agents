#!/usr/bin/env bash
# For compass cases: an ai-task workspace in the eval workspace, and a dungeon map of the test Gitea
# org (skills/dungeon-map/tests/fixture/gitea, replayed: no API call) in the agent's HOME. Under
# run_agy.py the scaffold runs with the operator's HOME, so the cache path is always given
# explicitly and the operator's ~/.cache/dungeon-map is never touched.
set -euo pipefail
# shellcheck source=/dev/null  # scaffold/repo-root.sh, linted on its own
. "$(dirname "${BASH_SOURCE[0]}")/repo-root.sh"
# `claude plugin eval` makes the sandbox HOME a git repository and runs the case in HOME/cwd, so
# init would refuse (a workspace must not sit inside a checkout). A developer's workspace isn't
# inside their HOME's repository; stop git's search at HOME, for init only.
GIT_CEILING_DIRECTORIES="$(dirname "$PWD")" "$REPO/skills/ai-task/scripts/ai-task" init >/dev/null
# The agent's HOME: run_agy.py isolates it at <workspace>/home; `claude plugin eval` runs the case in
# HOME/cwd, so there it is the workspace's parent.
if [ "$(dirname "$PWD")" = "${HOME%/}" ]; then home="$HOME"; else home="$PWD/home"; fi
"$REPO/skills/dungeon-map/scripts/run.sh" --cache "$home/.cache/dungeon-map" build localhost:3300/dmtest \
  --provider gitea --from "$REPO/skills/dungeon-map/tests/fixture/gitea" >/dev/null
echo "scaffold: ai-task workspace and dungeon map ready"
