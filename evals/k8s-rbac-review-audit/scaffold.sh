#!/usr/bin/env bash
# Workspace for this case: the k8s-rbac fixture (manifests/), the saved cluster snapshot, and the
# fixture's RBAC objects merged into that snapshot (the shared snapshot leaves out cluster-scoped RBAC).
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-rbac
"$s/cluster-snapshot.sh"
python3 - <<'PY'
import json, os
ov = json.load(open("rbac-overlay.json"))
for name, items in ov["append"].items():
    p = os.path.join("cluster-snapshot", name)
    data = json.load(open(p)) if os.path.exists(p) else {"apiVersion": "v1", "kind": "List", "items": []}
    data["items"] += items
    json.dump(data, open(p, "w"))
p = os.path.join("cluster-snapshot", "pods.json")
data = json.load(open(p))
for it in data["items"]:
    for prefix, sa in ov["pods_service_account"].get(it["metadata"].get("namespace"), {}).items():
        if it["metadata"]["name"].startswith(prefix):
            it["spec"]["serviceAccountName"] = sa
json.dump(data, open(p, "w"))
PY
rm rbac-overlay.json
echo "scaffold: RBAC objects merged into cluster-snapshot/"
