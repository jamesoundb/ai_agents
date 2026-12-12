#!/usr/bin/env bash
# Workspace for this case: the k8s-pss fixture (manifests/), the saved cluster snapshot, and
# the fixture's PSS objects merged into that snapshot.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-pss
"$s/cluster-snapshot.sh"
python3 - <<'PY'
import json, os
ov = json.load(open("pss-overlay.json"))
for name, items in ov["append"].items():
    p = os.path.join("cluster-snapshot", name)
    data = json.load(open(p)) if os.path.exists(p) else {"apiVersion": "v1", "kind": "List", "items": []}
    data["items"] += items
    json.dump(data, open(p, "w"))
PY
rm pss-overlay.json
echo "scaffold: PSS objects merged into cluster-snapshot/"
