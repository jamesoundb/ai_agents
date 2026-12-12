---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*legacy\.example\.test)(?=[\s\S]*edge-nginx)(?=[\s\S]*missing-gwclass)'
match: "contains"
---
Observed output of `python3 skills/cluster-graph/scripts/kubegraph.py ingress --from cluster-snapshot --repo .` (2026-12-12):
- `10. missing GatewayClass  Gateway/kg-helm/public-gw: references GatewayClass/missing-gwclass, which does not exist`
- `16. missing IngressClass  Ingress/kg-helm/shop-ingress: references IngressClass 'edge-nginx', which does not exist in the snapshot`
- `17. unencrypted HTTP-only  Ingress/kg-helm/shop-ingress: rule host(s) legacy.example.test have no matching entry in spec.tls[].hosts`
- `18. unencrypted HTTP-only  Gateway/kg-helm/public-gw: HTTP listener(s) (http) have no HTTPRoute RequestRedirect to https`
