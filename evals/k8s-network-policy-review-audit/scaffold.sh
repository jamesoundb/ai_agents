#!/usr/bin/env bash
# Workspace for this case: the k8s-netpol fixture (manifests/), the saved cluster snapshot, and
# the fixture's payments namespace NetworkPolicies/workloads merged into cluster-snapshot/.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-netpol
"$s/cluster-snapshot.sh"
python3 - <<'PY'
import json, os
with open("netpol-overlay.json", encoding="utf-8") as f:
    ov = json.load(f)
for name, items in ov["append"].items():
    p = os.path.join("cluster-snapshot", name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"apiVersion": "v1", "kind": "List", "items": []}
    data["items"] += items
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f)
PY
rm netpol-overlay.json
echo "scaffold: payments NetworkPolicy objects merged into cluster-snapshot/"
