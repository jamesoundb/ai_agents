#!/usr/bin/env bash
# Workspace for this case: the k8s-hygiene fixture (manifests/), the saved cluster snapshot, and
# the fixture's hygiene objects merged into cluster-snapshot/.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-hygiene
"$s/cluster-snapshot.sh"
python3 - <<'PY'
import json, os
ov = json.load(open("hygiene-overlay.json"))
for name, items in ov["append"].items():
    p = os.path.join("cluster-snapshot", name)
    data = json.load(open(p)) if os.path.exists(p) else {"apiVersion": "v1", "kind": "List", "items": []}
    data["items"] += items
    json.dump(data, open(p, "w"))
PY
rm hygiene-overlay.json
echo "scaffold: hygiene objects merged into cluster-snapshot/"
