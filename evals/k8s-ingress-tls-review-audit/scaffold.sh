#!/usr/bin/env bash
# Workspace for this case: the k8s-ingress-tls fixture (manifests/), the saved cluster snapshot,
# and the fixture's Ingress/Gateway/TLS/cert-manager objects merged into cluster-snapshot/.
set -euo pipefail
s="$(dirname "${BASH_SOURCE[0]}")/../scaffold"
"$s/lay-fixture.sh" k8s-ingress-tls
"$s/cluster-snapshot.sh"
python3 - <<'PY'
import json, os
ov = json.load(open("ingress-overlay.json"))
ar_path = os.path.join("cluster-snapshot", "api-resources.json")
ar = json.load(open(ar_path))
ar.extend(ov.get("api_resources", []))
json.dump(ar, open(ar_path, "w"))
for name, items in ov["append"].items():
    p = os.path.join("cluster-snapshot", name)
    data = json.load(open(p)) if os.path.exists(p) else {"apiVersion": "v1", "kind": "List", "items": []}
    data["items"] += items
    json.dump(data, open(p, "w"))
PY
rm ingress-overlay.json
echo "scaffold: Ingress/Gateway/TLS objects merged into cluster-snapshot/"
