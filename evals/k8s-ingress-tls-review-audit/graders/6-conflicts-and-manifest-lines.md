---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*shop-canary)(?=[\s\S]*shop\.example\.test)(?=[\s\S]*manifests/ingress\.yaml(:|#L)\d+)(?=[\s\S]*manifests/gateway\.yaml(:|#L)\d+)(?=[\s\S]*manifests/certs\.yaml(:|#L)\d+)'
match: "contains"
---
Observed output of `python3 skills/cluster-graph/scripts/kubegraph.py ingress --from cluster-snapshot --repo .` (2026-12-12):
- `11. conflicting host/path  Ingress/kg-faults/shop: host=shop.example.test path=/ pathType=Prefix is claimed by multiple Ingresses: Ingress/kg-faults/shop, Ingress/kg-helm/shop-canary, Ingress/kg-helm/shop-ingress`
- `defined at manifests/certs.yaml:2`, `manifests/gateway.yaml:2`, `manifests/gateway.yaml:22`, `manifests/ingress.yaml:2`, `manifests/ingress.yaml:40`
